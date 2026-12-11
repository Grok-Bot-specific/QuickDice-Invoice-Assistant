"""Local company-scoped settings, grants, HTTP quotas and Decimal reservations."""
from datetime import datetime,timezone
from decimal import Decimal
import hashlib,json,sqlite3,uuid
from pathlib import Path
from .config import VisionConfig,money


def now():return datetime.now(timezone.utc).isoformat()


class VisionLedger:
    def __init__(self,path):
        self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True)
        with self.db() as db:db.executescript('''
          CREATE TABLE IF NOT EXISTS vision_settings(company TEXT PRIMARY KEY,config TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS vision_batches(id TEXT PRIMARY KEY,company TEXT NOT NULL,budget TEXT NOT NULL,created TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS vision_grants(id TEXT PRIMARY KEY,company TEXT NOT NULL,sha TEXT NOT NULL,config_hash TEXT NOT NULL,pages TEXT NOT NULL,actor TEXT NOT NULL,created TEXT NOT NULL,revoked INTEGER NOT NULL DEFAULT 0);
          CREATE TABLE IF NOT EXISTS vision_calls(id TEXT PRIMARY KEY,company TEXT NOT NULL,sha TEXT NOT NULL,batch TEXT NOT NULL,kind TEXT NOT NULL,state TEXT NOT NULL,held_usd TEXT NOT NULL,cost_estimate_usd TEXT,usage TEXT,elapsed REAL,created TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS vision_cache(company TEXT NOT NULL,key TEXT NOT NULL,path TEXT NOT NULL,PRIMARY KEY(company,key));
          CREATE TABLE IF NOT EXISTS vision_grant_scopes(id TEXT PRIMARY KEY,scope TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS vision_result_index(company TEXT,sha TEXT,key TEXT,provider TEXT,model TEXT,path TEXT,created TEXT,PRIMARY KEY(company,key));
        ''')
        with self.db() as db:
            columns={row[1] for row in db.execute('PRAGMA table_info(vision_calls)')}
            if 'config_json' not in columns:db.execute("ALTER TABLE vision_calls ADD COLUMN config_json TEXT NOT NULL DEFAULT '{}'")
            if 'source' not in columns:db.execute("ALTER TABLE vision_calls ADD COLUMN source TEXT NOT NULL DEFAULT ''")

    def db(self):
        db=sqlite3.connect(self.path,timeout=10);db.row_factory=sqlite3.Row;return db

    def settings(self,company):
        with self.db() as db:row=db.execute('SELECT config FROM vision_settings WHERE company=?',(str(company),)).fetchone()
        return VisionConfig.load(json.loads(row[0])) if row else VisionConfig()

    def save(self,company,config):
        config.validate()
        with self.db() as db:
            db.execute('INSERT OR REPLACE INTO vision_settings VALUES (?,?)',(str(company),json.dumps(config.public())))
            # Editing a setting invalidates old transfer grants, even if toggled back later.
            db.execute('UPDATE vision_grants SET revoked=1 WHERE company=?',(str(company),))

    def batch(self,company,config):
        ident=uuid.uuid4().hex
        with self.db() as db:db.execute('INSERT INTO vision_batches VALUES (?,?,?,?)',(ident,str(company),config.batch_budget_usd,now()))
        return ident

    def grant(self,company,sha,config,pages,actor,scope=None):
        config.validate(for_call=True)
        if not actor.strip() or not pages or any(type(p) is not int or p<1 for p in pages):raise ValueError('需填写授权人并明确授权页面')
        ident=uuid.uuid4().hex
        from .transfer import validate
        scope=validate(scope,pages)
        if scope is not None and scope['pages']!=pages:raise ValueError('授权页码与传输范围不一致')
        with self.db() as db:
            db.execute('INSERT INTO vision_grants VALUES (?,?,?,?,?,?,?,0)',(ident,str(company),sha,config.fingerprint(),json.dumps(pages),actor.strip(),now()))
            if scope is not None:db.execute('INSERT INTO vision_grant_scopes VALUES (?,?)',(ident,json.dumps(scope,sort_keys=True)))
        return ident

    def authorized(self,grant,company,sha,config,pages,scope=None):
        with self.db() as db:row=db.execute('SELECT * FROM vision_grants WHERE id=?',(grant,)).fetchone()
        if not row or row['revoked'] or (row['company'],row['sha'],row['config_hash'],json.loads(row['pages']))!=(str(company),sha,config.fingerprint(),pages):raise ValueError('缺少该公司、PDF、页面和模型配置的有效数据传输授权')
        with self.db() as db:stored=db.execute('SELECT scope FROM vision_grant_scopes WHERE id=?',(grant,)).fetchone()
        if (json.loads(stored[0]) if stored else None)!=scope:raise ValueError('页面/区域授权与实际发送内容不一致')

    def reserve(self,company,sha,batch,config,kind,held,source=''):
        held=money(held);ident=uuid.uuid4().hex
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            b=db.execute('SELECT * FROM vision_batches WHERE id=? AND company=?',(batch,str(company))).fetchone()
            if not b:raise ValueError('批次无效或属于其他公司')
            count=db.execute('SELECT COUNT(*) FROM vision_calls WHERE company=? AND sha=?',(str(company),sha)).fetchone()[0]
            if count>=config.max_calls:raise ValueError('已达到单票 HTTP 调用上限；没有自动重试')
            spent=sum((Decimal(r[0]) for r in db.execute('SELECT held_usd FROM vision_calls WHERE batch=?',(batch,))),Decimal(0))
            limit=min(money(b['budget']),money(config.batch_budget_usd))
            if spent+held>limit or (kind=='count' and spent>=limit):raise ValueError('批次预算不足，未继续发送请求')
            db.execute('INSERT INTO vision_calls(id,company,sha,batch,kind,state,held_usd,cost_estimate_usd,usage,elapsed,created,config_json,source) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (ident,str(company),sha,batch,kind,'reserved',str(held),None,None,None,now(),json.dumps(config.public()),str(source)))
        return ident

    def finish(self,ident,state,elapsed,usage=None,cost=None):
        with self.db() as db:
            if cost is None:db.execute('UPDATE vision_calls SET state=?,elapsed=?,usage=? WHERE id=?',(state,elapsed,json.dumps(usage),ident))
            else:db.execute('UPDATE vision_calls SET state=?,elapsed=?,usage=?,cost_estimate_usd=?,held_usd=? WHERE id=?',(state,elapsed,json.dumps(usage),str(cost),str(cost),ident))

    def recover(self,company):
        with self.db() as db:db.execute("UPDATE vision_calls SET state='indeterminate' WHERE company=? AND state='reserved'",(str(company),))

    def cache(self,company,key,path=None):
        with self.db() as db:
            if path is not None:db.execute('INSERT OR REPLACE INTO vision_cache VALUES (?,?,?)',(str(company),key,str(path)));return
            row=db.execute('SELECT path FROM vision_cache WHERE company=? AND key=?',(str(company),key)).fetchone()
        return Path(row[0]) if row else None

    def calls(self,company):
        with self.db() as db:return [dict(r) for r in db.execute('SELECT * FROM vision_calls WHERE company=? ORDER BY created',(str(company),))]

    def index_result(self,company,sha,key,provider,model,path):
        # The existing table is keyed by (company,key). Namespace every new key
        # by its complete identity so shared batch keys cannot overwrite another
        # invoice or model. Historical rows stay untouched and remain queryable.
        identity=json.dumps([str(sha),str(key),str(provider),str(model)],ensure_ascii=False,separators=(',',':'))
        safe_key='v2:'+hashlib.sha256(identity.encode('utf-8')).hexdigest()
        with self.db() as db:db.execute('INSERT OR REPLACE INTO vision_result_index VALUES (?,?,?,?,?,?,?)',(str(company),sha,safe_key,provider,model,str(path),now()))
    def results(self,company,sha):
        with self.db() as db:records=[dict(r) for r in db.execute('SELECT * FROM (SELECT * FROM vision_result_index WHERE company=? AND sha=? ORDER BY created DESC LIMIT 20) ORDER BY created',(str(company),sha))]
        from ..relocation import relocated,ROOT
        for record in records:record['path']=str(relocated(record['path']))
        # The historical batch used a provider-only index key, so only the last
        # invoice survived in that table. Restore read-only lookup from its
        # preserved per-invoice index; never rewrite the original audit records.
        if self.path.resolve()==(ROOT/'data/vision.sqlite3').resolve():
            index=ROOT/'docs/phase2a4/LIVE-INDEX.json'
            if index.is_file():
                try:
                    batch=json.loads(index.read_text(encoding='utf-8'))
                    if str(batch['company'])==str(company):
                        for invoice in batch['files']:
                            if invoice['sha256']!=sha:continue
                            for provider,entry in invoice['providers'].items():
                                path=relocated(entry['candidate_path'])
                                candidate=json.loads(path.read_text(encoding='utf-8'))
                                if str(candidate['company_id'])!=str(company) or candidate['sha256']!=sha or candidate.get('provider')!=provider or candidate.get('simulated'):continue
                                if not any(r['path']==str(path) for r in records):
                                    records.append(dict(company=str(company),sha=sha,provider=provider,model=candidate['model'],path=str(path),key='historical-batch-readonly',created=batch['created']))
                except (OSError,ValueError,KeyError,TypeError):pass
        return records

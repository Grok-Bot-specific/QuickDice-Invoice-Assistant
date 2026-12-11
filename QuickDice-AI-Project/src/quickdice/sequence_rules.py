"""Versioned DRY_RUN rule heads. Never rewrites or recycles an allocation."""
import re
from datetime import datetime,timezone

SCHEMA='''
CREATE TABLE IF NOT EXISTS stock_rule_versions(company_id INTEGER NOT NULL,name TEXT NOT NULL,version INTEGER NOT NULL,start_code TEXT NOT NULL,next_offset INTEGER NOT NULL,created TEXT NOT NULL,mode TEXT NOT NULL DEFAULT 'DRY_RUN',PRIMARY KEY(company_id,name,version));
CREATE TABLE IF NOT EXISTS stock_rule_heads(company_id INTEGER NOT NULL,name TEXT NOT NULL,version INTEGER NOT NULL,PRIMARY KEY(company_id,name));
CREATE TABLE IF NOT EXISTS code_allocation_status(company_id INTEGER NOT NULL,task_id TEXT NOT NULL,item_key TEXT NOT NULL,status TEXT NOT NULL,reason TEXT NOT NULL,created TEXT NOT NULL,PRIMARY KEY(company_id,task_id,item_key));
CREATE TABLE IF NOT EXISTS review_code_adoptions(company_id INTEGER NOT NULL,task_id TEXT NOT NULL,item_key TEXT NOT NULL,revision TEXT NOT NULL,source TEXT NOT NULL,code TEXT NOT NULL,reviewer TEXT NOT NULL,created TEXT NOT NULL,PRIMARY KEY(company_id,task_id,item_key,revision,source,code));
CREATE TABLE IF NOT EXISTS code_allocation_versions(company_id INTEGER NOT NULL,task_id TEXT NOT NULL,item_key TEXT NOT NULL,group_name TEXT NOT NULL,version INTEGER NOT NULL,PRIMARY KEY(company_id,task_id,item_key));
'''

def now():return datetime.now(timezone.utc).isoformat()

def ensure_head(con,company,row):
    head=con.execute('SELECT version FROM stock_rule_heads WHERE company_id=? AND name=?',(company,row['name'])).fetchone()
    if head:return head[0]
    con.execute('INSERT INTO stock_rule_heads VALUES (?,?,1)',(company,row['name']))
    con.execute('INSERT OR IGNORE INTO stock_rule_versions VALUES (?,?,1,?,?,?,?)',(company,row['name'],row['start_code'],row['next_offset'],now(),'DRY_RUN'))
    return 1

def initialize(con):
    con.executescript(SCHEMA)
    for table in ('stock_rules','stock_rule_archive'):
        for row in con.execute('SELECT * FROM '+table).fetchall():ensure_head(con,row['company_id'],row)
    con.execute('INSERT OR IGNORE INTO code_allocation_versions SELECT company_id,task_id,item_key,original_group,1 FROM code_allocations')

def parts(code):
    match=re.fullmatch(r'(.*?)([0-9]+)',code)
    return (match[1],len(match[2]),int(match[2])) if match else None

def previous(con,company,name):
    row=con.execute('SELECT * FROM stock_rules WHERE company_id=? AND name=?',(company,name)).fetchone()
    return row or con.execute('SELECT * FROM stock_rule_archive WHERE company_id=? AND name=? COLLATE NOCASE',(company,name)).fetchone()

def validate(con,company,rules):
    names=[r.name for r in rules]
    if len({n.casefold() for n in names})!=len(names):raise ValueError('Stock Group 名称不能重复')
    production=bool(con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='export_code_reservations'").fetchone())
    changes=[]
    for rule in rules:
        rule.validate()
        if not rule.enabled and not any(r.name==rule.replacement and r.enabled for r in rules):
            raise ValueError(f'{rule.name}: 替代分组必须是本公司已启用的分组')
        old=previous(con,company,rule.name)
        changed=not old or old['start_code']!=rule.start_code
        if (changed or old and old['enabled'] and not rule.enabled) and rule.start_code:
            proposed=parts(rule.start_code)
            for other in rules:
                op=parts(other.start_code)
                if other.name!=rule.name and not other.enabled and proposed and op and op[0]==proposed[0]:raise ValueError(f'{rule.name}: 新序列与 {other.name} 的未来编号范围冲突')
        if changed:
            production_history=production and con.execute('SELECT 1 FROM export_code_reservations WHERE company_id=? AND group_name=? LIMIT 1',(company,rule.name)).fetchone()
            used=bool(production_history or old and (old['next_offset'] or con.execute('SELECT 1 FROM code_allocations WHERE company_id=? AND original_group=? LIMIT 1',(company,rule.name)).fetchone()))
            # 已经发过号的分组不允许把起点退回到已用范围：回收编号会让新票拿到重复号。
            proposed=parts(rule.start_code)
            old_parts=parts(old['start_code']) if old and old['start_code'] else None
            # 只比同一前缀：换成另一个前缀（如 MTRL- → MAMD-）是新序列，不会与旧号重叠
            if used and proposed and old_parts and proposed[0].casefold()==old_parts[0].casefold():
                consumed=old_parts[2]+(old['next_offset'] or 0)
                if proposed[2]<=consumed:
                    raise ValueError(f'{rule.name}: 新起点 {rule.start_code} 与已占用编号冲突（已分配到 {consumed}）')
            head=con.execute('SELECT version FROM stock_rule_heads WHERE company_id=? AND name=?',(company,rule.name)).fetchone()
            changes.append(dict(name=rule.name,old=old['start_code'] if old else '',start=rule.start_code,version=(head[0]+1 if head else 1),history=used))
    return changes

def apply(con,company,rule,old):
    if old:version=ensure_head(con,company,old)
    else:version=0
    if old and old['start_code']==rule.start_code:return old['next_offset']
    version+=1
    con.execute('INSERT INTO stock_rule_versions VALUES (?,?,?,?,?,?,?)',(company,rule.name,version,rule.start_code,0,now(),'DRY_RUN'))
    con.execute('INSERT OR REPLACE INTO stock_rule_heads VALUES (?,?,?)',(company,rule.name,version))
    return 0

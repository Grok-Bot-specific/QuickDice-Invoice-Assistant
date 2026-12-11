"""Model-center metadata and SYNTHETIC-only probes. No invoice inputs accepted."""
import base64,http.client,ssl,json,re,sqlite3,time,uuid
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from urllib.parse import urlencode
from .ledger import now
from .config import money
from .gemini import GeminiProvider,VisionError
from .registry import REGISTRY,info


def reference_quote(model):
    """Dated paid-rate reference for SYNTHETIC probes only; never activates invoice AI."""
    from datetime import datetime,date,timezone,timedelta
    checked=date(2026,10,27);today=datetime.now(timezone(timedelta(hours=3))).date()
    if not 0<=(today-checked).days<=7:return None
    prices={'gemini-3.8-flash':('0.75','3.75'),'gemini-3.6-flash':('0.75','3.75'),'gemini-3.5-flash-lite':('0.30','2.50'),'deepseek-flash':('0.30','1.20')}
    if model not in prices:return None
    a,b=prices[model]
    return dict(model=model,input=a,output=b,checked_on=checked.isoformat(),source='https://api-docs.deepseek.com/quick_start/pricing/' if model=='deepseek-flash' else 'https://ai.google.dev/gemini-api/docs/pricing')


def safe_error(exc):
    value=str(exc)
    if isinstance(exc,VisionError) and re.fullmatch(r'http_\d{3}|invalid_endpoint|transport_or_json_failure|response_too_large',value):return value
    known={'请求次数上限，未发送后续测试','预算不足，未发送后续测试','请在高级设置核对所选模型的输入/输出价格后再测试','缺少可靠输入上限，无法保守预留预算','该平台暂未启用合成生成适配；不会转发到其他服务'}
    known.add('共享批次预算不足，未发送后续测试')
    if isinstance(exc,ValueError) and value in known:return value
    if isinstance(exc,ValueError) and value=='输出 Tokens 超过官方模型上限，未发送生成请求':return value
    return 'request_or_response_failed'


class CatalogStore:
    def __init__(self,path):
        self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True)
        with self.db() as db:db.executescript('''
          CREATE TABLE IF NOT EXISTS platforms(company TEXT,id TEXT,kind TEXT,label TEXT,status TEXT,PRIMARY KEY(company,id));
          CREATE TABLE IF NOT EXISTS models(company TEXT,profile TEXT,id TEXT,label TEXT,inputs TEXT,raw TEXT,tests TEXT,updated TEXT,PRIMARY KEY(company,profile,id));
          CREATE TABLE IF NOT EXISTS experiments(id TEXT PRIMARY KEY,company TEXT,profile TEXT,model TEXT,mode TEXT,state TEXT,details TEXT,held TEXT,created TEXT);
          CREATE TABLE IF NOT EXISTS platform_setup(company TEXT,profile TEXT,endpoint TEXT DEFAULT '',verified_at TEXT DEFAULT '',verification_kind TEXT DEFAULT '',applied INTEGER DEFAULT 0,PRIMARY KEY(company,profile));
          CREATE TABLE IF NOT EXISTS default_models(company TEXT PRIMARY KEY,profile TEXT,model TEXT,updated TEXT);
          CREATE TABLE IF NOT EXISTS credential_state(company TEXT,profile TEXT,configured INTEGER,updated TEXT,PRIMARY KEY(company,profile));
        ''')
        from .probe_budget import SCHEMA
        with self.db() as db:db.executescript(SCHEMA)
    def db(self):
        db=sqlite3.connect(self.path,timeout=10);db.row_factory=sqlite3.Row;return db
    def profiles(self,company):
        """Only platform metadata; no credential reads."""
        with self.db() as db:
            db.execute('INSERT OR IGNORE INTO platforms VALUES (?,?,?,?,?)',(str(company),'gemini','gemini','Google Gemini','未验证'))
            return [dict(r) for r in db.execute('SELECT * FROM platforms WHERE company=? ORDER BY rowid',(str(company),))]
    def credential_status(self,company,profile,value=None):
        with self.db() as db:
            if value is not None:db.execute('INSERT OR REPLACE INTO credential_state VALUES (?,?,?,?)',(str(company),profile,int(value),now()))
            row=db.execute('SELECT configured FROM credential_state WHERE company=? AND profile=?',(str(company),profile)).fetchone()
        return bool(row[0]) if row else None
    def add(self,company,kind,label):
        if kind not in (*REGISTRY,'manual') or not label.strip():raise ValueError('请选择平台类型并填写名称')
        ident='profile_'+uuid.uuid4().hex[:16]
        with self.db() as db:db.execute('INSERT INTO platforms VALUES (?,?,?,?,?)',(str(company),ident,kind,label.strip(),'未验证'))
        return ident
    def profile(self,company,ident):
        with self.db() as db:row=db.execute('SELECT * FROM platforms WHERE company=? AND id=?',(str(company),ident)).fetchone()
        if not row:raise ValueError('平台不属于当前公司')
        return dict(row)
    def status(self,company,ident,state):
        with self.db() as db:db.execute('UPDATE platforms SET status=? WHERE company=? AND id=?',(state,str(company),ident))
    def invalidate(self,company,ident):
        with self.db() as db:
            prior=[dict(r) for r in db.execute('SELECT id,tests FROM models WHERE company=? AND profile=?',(str(company),ident))]
            db.execute('INSERT INTO experiments VALUES (?,?,?,?,?,?,?,?,?)',(uuid.uuid4().hex,str(company),ident,'*','credential_change','prior_tests_archived',json.dumps({'previous':prior}),'0',now()))
            db.execute("UPDATE models SET tests='{}' WHERE company=? AND profile=?",(str(company),ident))
            db.execute("UPDATE platform_setup SET verified_at='',verification_kind='',applied=0 WHERE company=? AND profile=?",(str(company),ident))
            db.execute('DELETE FROM default_models WHERE company=? AND profile=?',(str(company),ident))
    def ensure_registry(self,company):
        import hashlib
        self.profiles(company)
        from .registry import VISION_CAPABLE
        with self.db() as db:
            for kind,p in REGISTRY.items():
                # 客户版只保留能读图 + 结构化输出的平台
                if kind not in VISION_CAPABLE:
                    continue
                ident='gemini' if kind=='gemini' else 'profile_'+hashlib.sha256(kind.encode()).hexdigest()[:16]
                db.execute('INSERT OR IGNORE INTO platforms VALUES (?,?,?,?,?)',(str(company),ident,kind,p.name,'未验证'))
    def setup(self,company,profile):
        self.profile(company,profile)
        with self.db() as db:row=db.execute('SELECT * FROM platform_setup WHERE company=? AND profile=?',(str(company),profile)).fetchone()
        return dict(row) if row else dict(endpoint='',verified_at='',verification_kind='',applied=0)
    def endpoint(self,company,profile,value):
        from urllib.parse import urlsplit
        value=value.strip();parsed=urlsplit(value)
        if value and (parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment):raise ValueError('Endpoint 必须为不含密钥、查询参数或用户信息的 HTTPS 地址')
        current=self.setup(company,profile)
        if current['endpoint']!=value:
            self.invalidate(company,profile)
            with self.db() as db:db.execute('INSERT OR REPLACE INTO platform_setup VALUES (?,?,?,?,?,?)',(str(company),profile,value,'','',0))
    def verified(self,company,profile,simulated=False):
        old=self.setup(company,profile)
        with self.db() as db:db.execute('INSERT OR REPLACE INTO platform_setup VALUES (?,?,?,?,?,?)',(str(company),profile,old['endpoint'],now(),'simulated' if simulated else 'real',old['applied'] if not simulated else 0))
    def apply_platform(self,company,profile):
        setup=self.setup(company,profile);p=self.profile(company,profile)
        if not setup['verified_at'] or setup['verification_kind']!='real' or info(p['kind']).adapter=='candidate':raise ValueError('平台尚未通过真实连接验证，不能应用；模拟验证不生效')
        with self.db() as db:
            db.execute('UPDATE platform_setup SET applied=1 WHERE company=? AND profile=?',(str(company),profile))
            db.execute('INSERT INTO experiments VALUES (?,?,?,?,?,?,?,?,?)',(uuid.uuid4().hex,str(company),profile,'','apply_platform','applied',json.dumps(dict(scope='local_configuration',financial_invoice_uploaded=False)),'0',now()))
    def connection_failed(self,company,profile):
        with self.db() as db:
            db.execute("UPDATE platform_setup SET verification_kind='failed',applied=0 WHERE company=? AND profile=?",(str(company),profile))
            db.execute('DELETE FROM default_models WHERE company=? AND profile=?',(str(company),profile))
    def eligible_profiles(self,company):
        return [p for p in self.profiles(company) if self.setup(company,p['id'])['applied'] and self.setup(company,p['id'])['verification_kind']=='real']
    def require_model(self,company,profile,model):
        if not any(p['id']==profile for p in self.eligible_profiles(company)):raise ValueError('请先验证并应用平台')
        row=next((m for m in self.models(company,profile) if m['id']==model),None)
        tests=json.loads(row['tests']) if row else {}
        if not all(tests.get(k,{}).get('status')=='passed' and not tests[k].get('simulated') for k in ('accessible','text','image','structured','invoice')):raise ValueError('模型需通过访问、文字、图片、结构化及最小发票测试；模拟结果不能应用')
        if self.profile(company,profile)['kind'] not in ('gemini','deepseek'):raise ValueError('该平台尚未实现视觉适配')
    def apply_model(self,company,profile,model):
        self.require_model(company,profile,model)
        with self.db() as db:
            previous=db.execute('SELECT profile,model FROM default_models WHERE company=?',(str(company),)).fetchone()
            db.execute('INSERT OR REPLACE INTO default_models VALUES (?,?,?,?)',(str(company),profile,model,now()))
            db.execute('INSERT INTO experiments VALUES (?,?,?,?,?,?,?,?,?)',(uuid.uuid4().hex,str(company),profile,model,'apply_model','applied',json.dumps(dict(previous=dict(previous) if previous else None,scope='local_configuration',financial_invoice_uploaded=False)),'0',now()))
    def default(self,company):
        with self.db() as db:row=db.execute('SELECT * FROM default_models WHERE company=?',(str(company),)).fetchone()
        if not row:return None
        data=dict(row);setup=self.setup(company,data['profile'])
        model=next((m for m in self.models(company,data['profile']) if m['id']==data['model']),None)
        tests=json.loads(model['tests']) if model else {}
        if not setup['applied'] or setup['verification_kind']!='real' or not all(tests.get(k,{}).get('status')=='passed' and not tests[k].get('simulated') for k in ('accessible','text','image','structured','invoice')):return None
        return data
    def models(self,company,profile):
        with self.db() as db:return [dict(r) for r in db.execute('SELECT * FROM models WHERE company=? AND profile=? ORDER BY id',(str(company),profile))]
    def upsert(self,company,profile,model,label,inputs,raw):
        if not re.fullmatch(r'[A-Za-z0-9._-]{1,120}',model):raise ValueError('模型 ID 无效')
        with self.db() as db:
            old=db.execute('SELECT tests FROM models WHERE company=? AND profile=? AND id=?',(str(company),profile,model)).fetchone()
            db.execute('INSERT OR REPLACE INTO models VALUES (?,?,?,?,?,?,?,?)',(str(company),profile,model,label or model,json.dumps(inputs),json.dumps(raw,ensure_ascii=False),old[0] if old else '{}',now()))
    def experiment(self,company,profile,model,mode,limit,cap):
        ident=uuid.uuid4().hex;held=money(cap)
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            count=db.execute('SELECT COUNT(*) FROM experiments WHERE company=? AND profile=? AND model=?',(str(company),profile,model)).fetchone()[0]
            if count>=limit:raise ValueError('达到该模型测试次数上限，请先检查已有实验记录')
            db.execute('INSERT INTO experiments VALUES (?,?,?,?,?,?,?,?,?)',(ident,str(company),profile,model,mode,'authorized','{}',str(held),now()))
        return ident
    def finish(self,ident,state,details,held):
        with self.db() as db:db.execute('UPDATE experiments SET state=?,details=?,held=? WHERE id=?',(state,json.dumps(details,ensure_ascii=False),str(held),ident))
    def save_tests(self,company,profile,model,tests):
        with self.db() as db:
            row=db.execute('SELECT tests FROM models WHERE company=? AND profile=? AND id=?',(str(company),profile,model)).fetchone()
            merged=json.loads(row[0]) if row else {};merged.update(tests)
            db.execute('UPDATE models SET tests=?,updated=? WHERE company=? AND profile=? AND id=?',(json.dumps(merged,ensure_ascii=False),now(),str(company),profile,model))
    def records(self,company):
        with self.db() as db:return [dict(r) for r in db.execute('SELECT * FROM experiments WHERE company=? ORDER BY created DESC,rowid DESC',(str(company),))]
    def last_test(self,company,profile,model):
        with self.db() as db:row=db.execute("SELECT MAX(created) FROM experiments WHERE company=? AND profile=? AND model=? AND mode IN ('access','text','image','structured','invoice','all','invoice_suite','synthetic_invoice','blurred_invoice','pdf','multimodal_suite') AND state NOT IN ('authorized','running')",(str(company),profile,model)).fetchone()
        return row[0] if row and row[0] else None


class ModelTransport:
    def get(self,kind,resource,key,token=None):
        if kind=='gemini':
            host='generativelanguage.googleapis.com';headers={'x-goog-api-key':key}
            if resource=='list':path='/v1beta/models?'+urlencode({'pageSize':100,**({'pageToken':token} if token else {})})
            elif re.fullmatch(r'[A-Za-z0-9._-]{1,120}',resource):path='/v1beta/models/'+resource
            else:raise VisionError('invalid_endpoint')
        elif kind=='deepseek':host='api.deepseek.com';path='/models';headers={'Authorization':'Bearer '+key}
        else:raise ValueError('该平台暂未实现官方枚举，可手动添加模型 ID')
        conn=http.client.HTTPSConnection(host,timeout=30,context=ssl.create_default_context())
        try:
            conn.request('GET',path,headers=headers);response=conn.getresponse();raw=response.read(2_000_001)
            if response.status!=200:raise VisionError('http_'+str(response.status))
            if len(raw)>2_000_000 or key in raw.decode('utf-8'):raise VisionError('response_too_large')
            return json.loads(raw)
        except VisionError:raise
        except Exception:raise VisionError('transport_or_json_failure') from None
        finally:conn.close()
    def generate(self,model,body,key):return GeminiProvider().post(model,'generateContent',body,key)
    def generate_for(self,kind,model,body,key):
        if kind=='gemini':return self.generate(model,body,key)
        from .deepseek import DeepSeekProvider,from_gemini
        return DeepSeekProvider().post(model,from_gemini(body,model),key)


def declared_model(raw,kind):
    name=raw.get('name' if kind=='gemini' else 'id','')
    model=name.removeprefix('models/')
    inputs=raw.get('inputModalities' if kind=='gemini' else 'input_modalities')
    # generateContent alone proves neither image input nor JSON Schema support.
    return model,raw.get('displayName' if kind=='gemini' else 'name',model),inputs if isinstance(inputs,list) else None


def synthetic_body(mode,model,output_limit=512):
    if mode in ('synthetic_invoice','blurred_invoice'):
        from .synthetic import invoice_body
        return invoice_body(model,output_limit,blurred=mode=='blurred_invoice')
    if mode=='pdf':
        from .synthetic import pdf_body
        return pdf_body(model,output_limit)
    parts=[{'text':'Reply with only READY.'}]
    generation={'maxOutputTokens':output_limit,'candidateCount':1,'temperature':0}
    if model.startswith('gemini-2.5-flash'):generation['thinkingConfig']={'thinkingBudget':0}
    if mode=='image':
        from PIL import Image,ImageDraw
        image=Image.new('RGB',(96,96),'white');draw=ImageDraw.Draw(image)
        from PIL import ImageFont
        try:font=ImageFont.truetype('arial.ttf',64)
        except OSError:font=ImageFont.load_default(size=64)
        draw.text((28,8),'7',fill='black',font=font);buffer=BytesIO();image.save(buffer,format='PNG')
        parts=[{'text':'Read the single digit in this SYNTHETIC test image. Reply with only the digit.'},
            {'inlineData':{'mimeType':'image/png','data':base64.b64encode(buffer.getvalue()).decode()}}]
    if mode=='structured':
        parts=[{'text':'Return an object with marker equal to READY. SYNTHETIC TEST ONLY.'}]
        generation.update(responseMimeType='application/json',responseJsonSchema={'type':'object','properties':{'marker':{'type':'string'}},'required':['marker'],'additionalProperties':False})
    if mode=='invoice':
        from PIL import Image,ImageDraw
        image=Image.new('RGB',(640,200),'white');draw=ImageDraw.Draw(image)
        draw.text((20,20),'SYNTHETIC TEST - NOT A REAL INVOICE\nInvoice No: SYNTHETIC-001\nInvoice Total: 12.34 SAR',fill='black',spacing=15)
        buffer=BytesIO();image.save(buffer,format='PNG')
        parts=[{'text':'Read only the printed invoice number and total. Return invoice_no and invoice_total as strings. No inference. This is synthetic nonfinancial test data.'},{'inlineData':{'mimeType':'image/png','data':base64.b64encode(buffer.getvalue()).decode()}}]
        generation.update(responseMimeType='application/json',responseJsonSchema={'type':'object','properties':{'invoice_no':{'type':'string'},'invoice_total':{'type':'string'}},'required':['invoice_no','invoice_total'],'additionalProperties':False})
    return {'contents':[{'role':'user','parts':parts}],'generationConfig':generation}


def run_experiment(store,vault,company,profile_id,mode,model,actor,approved,max_requests=4,budget='1.00',rates=None,transport=None,cancelled=None,output_limit=512,budget_group=None,progress=None):
    """Only built-in synthetic inputs; no file/document parameter or invoice path."""
    if mode=='quick':
        from .quick_probe import run
        return run(store,vault,company,profile_id,model,actor,approved,transport,cancelled,progress)
    if not approved or not actor.strip():raise ValueError('需明确授权元数据/合成测试并填写授权人')
    if mode not in ('discover','access','text','image','structured','invoice','all','invoice_suite','synthetic_invoice','blurred_invoice','pdf','multimodal_suite'):raise ValueError('未知测试方式')
    if type(max_requests) is not int or not 1<=max_requests<=6:raise ValueError('测试请求上限为 1–6')
    if type(output_limit) is not int or not 256<=output_limit<=32768:raise ValueError('输出 Tokens 上限为 256–32768')
    profile=store.profile(company,profile_id);key=vault.get(company,profile_id)
    if profile['kind'] not in ('gemini','deepseek'):raise ValueError('此平台尚未接入连接适配，不会发送请求')
    if not key:raise ValueError('没有安全保存的 API Key；未发出请求')
    transport=transport or ModelTransport();cancelled=cancelled or (lambda:False)
    if mode!='discover' and not getattr(transport,'simulated',False) and not any(p['id']==profile_id for p in store.eligible_profiles(company)):
        raise ValueError('请先验证并应用平台；未发送模型请求')
    ceiling=money(budget)
    if ceiling<=0:raise ValueError('测试预算必须大于零')
    ident=store.experiment(company,profile_id,model,mode,20,'0')
    from .probe_budget import group,link,hold
    budget_group=budget_group or group(store,company,budget)
    link(store,company,ident,budget_group)
    store.finish(ident,'authorized',dict(actor=actor,approved=True,provider=profile['kind'],model=model,mode=mode,budget_group=budget_group,requests=0,scope='metadata_only' if mode=='discover' else 'synthetic_only'),'0')
    steps={};requests=0;spent=Decimal(0);uncertain=Decimal(0);start=time.perf_counter();verified_response=False
    def check():
        nonlocal requests
        if cancelled():raise InterruptedError()
        if requests>=max_requests:raise ValueError('请求次数上限，未继续发送')
        requests+=1
    def marked_steps():
        if getattr(transport,'simulated',False):
            for value in steps.values():
                if isinstance(value,dict):value['simulated']=True
        return steps
    try:
        if mode=='discover':
            token=None;listed=0
            for _ in range(min(max_requests,3)):
                check();response=transport.get(profile['kind'],'list',key,token)
                if key in json.dumps(response):raise ValueError('credential_echo')
                verified_response=True
                store.verified(company,profile_id,bool(getattr(transport,'simulated',False)))
                data=response.get('models' if profile['kind']=='gemini' else 'data')
                if not isinstance(data,list):raise ValueError('invalid_model_list')
                for raw in data:
                    if cancelled():raise InterruptedError()
                    mid,label,inputs=declared_model(raw,profile['kind']);store.upsert(company,profile_id,mid,label,inputs,raw);listed+=1
                token=response.get('nextPageToken') if profile['kind']=='gemini' else None
                if not token:break
            steps=dict(credentials={'status':'passed','scope':'官方模型列表接口'},listed=listed,partial=bool(token))
            store.status(company,profile_id,('模拟 · ' if getattr(transport,'simulated',False) else '')+'凭据可用于列表；模型能力仍需测试')
        else:
            if not re.fullmatch(r'[A-Za-z0-9._-]{1,120}',model):raise ValueError('模型 ID 无效')
            if not any(row['id']==model for row in store.models(company,profile_id)):store.upsert(company,profile_id,model,model,None,{'origin':'manual_test_requested'})
            steps['accessible']={'status':'running'}
            check();meta=transport.get(profile['kind'],model,key)
            if key in json.dumps(meta):raise ValueError('credential_echo')
            if profile['kind']=='deepseek':meta=next((m for m in meta.get('data',[]) if m.get('id')==model),None)
            if not isinstance(meta,dict):raise ValueError('model_not_accessible')
            mid,label,inputs=declared_model(meta,profile['kind'])
            if mid!=model:raise ValueError('model_identity_mismatch')
            store.upsert(company,profile_id,mid,label,inputs,meta);steps['accessible']={'status':'passed'}
            if mode!='access':
                if not rates or rates.get('model')!=model:raise ValueError('请在高级设置核对所选模型的输入/输出价格后再测试')
                in_rate=money(rates['input']);out_rate=money(rates['output'])
                if in_rate<=0 or out_rate<=0:raise ValueError('测试不默认免费额度')
                limit=meta.get('inputTokenLimit' if profile['kind']=='gemini' else 'context_window')
                if type(limit) is not int or not 1<=limit<=10_000_000:raise ValueError('缺少可靠输入上限，无法保守预留预算')
                cap=meta.get('outputTokenLimit' if profile['kind']=='gemini' else 'max_output_tokens')
                if type(cap) is int and output_limit>cap:raise ValueError('输出 Tokens 超过官方模型上限，未发送生成请求')
                reserve=(Decimal(limit)*in_rate+Decimal(output_limit)*out_rate)/1_000_000
                kinds=('text','image','structured','pdf','synthetic_invoice') if mode=='multimodal_suite' else ('text','image','structured','invoice') if mode=='invoice_suite' else ('text','image','structured') if mode=='all' else (mode,)
                for kind in kinds:
                    if kind=='pdf' and profile['kind']=='deepseek':
                        steps[kind]=dict(status='unsupported',scope='synthetic_only',reason='本适配器不发送原生 PDF；可单独测试页面图片');continue
                    if kind in ('image','invoice','synthetic_invoice','blurred_invoice') and inputs is not None and 'image' not in [str(i).lower() for i in inputs]:
                        steps[kind]=dict(status='unsupported',reason='官方模型元数据未声明图片输入');break
                    if requests>=max_requests:raise ValueError('请求次数上限，未发送后续测试')
                    if spent+uncertain+reserve>ceiling:raise ValueError('预算不足，未发送后续测试')
                    body=synthetic_body(kind,model,output_limit)
                    steps[kind]={'status':'running','scope':'synthetic_only'}
                    hold(store,ident,spent+uncertain+reserve)
                    uncertain+=reserve;store.finish(ident,'running',dict(steps=steps,requests=requests,actor=actor,approved=True,provider=profile['kind'],model=model,budget_group=budget_group,scope='synthetic_only'),spent+uncertain)
                    call_start=time.perf_counter();check();response=transport.generate_for(profile['kind'],model,body,key) if hasattr(transport,'generate_for') else transport.generate(model,body,key)
                    if key in json.dumps(response):raise ValueError('credential_echo')
                    if profile['kind']=='deepseek':
                        from .deepseek import unpack
                        text,usage,finished=unpack(response)
                    else:
                        candidate=response.get('candidates',[{}])[0];text=''.join(p.get('text','') for p in candidate.get('content',{}).get('parts',[]) if not p.get('thought'));usage=response.get('usageMetadata',{});finished=candidate.get('finishReason')=='STOP'
                    expected={'invoice_no':'SYNTHETIC-001','invoice_total':'12.34'} if kind=='invoice' else {'marker':'READY'}
                    evaluation=None
                    try:
                        if kind in ('synthetic_invoice','blurred_invoice'):
                            from .synthetic import evaluate
                            from .schema import normalize_result
                            payload=json.loads(text);normalize_result(payload,company,'synthetic',2,profile['kind'],model);evaluation=evaluate(payload);passed=finished and evaluation['passed']
                        elif kind=='pdf':passed=finished and json.loads(text)==dict(invoice_no='SYN-PA23-001',total='74.75',item_count=4)
                        else:passed=finished and (text.strip()=='READY' if kind=='text' else text.strip()=='7' if kind=='image' else json.loads(text)==expected)
                    except (ValueError,TypeError):passed=False
                    prompt=usage.get('promptTokenCount');total=usage.get('totalTokenCount')
                    estimated=None
                    if type(prompt) is int and type(total) is int and total>=prompt>=0:
                        cost=(Decimal(prompt)*in_rate+Decimal(total-prompt)*out_rate)/1_000_000;uncertain-=reserve;spent+=cost;estimated=str(cost)
                    steps[kind]=dict(status='passed' if passed else 'failed',scope='synthetic_only',input_type='pdf' if kind=='pdf' else 'images' if kind in ('image','invoice','synthetic_invoice','blurred_invoice') else 'text',usage=usage,estimated_usd=estimated,cost_status='tariff_estimate_not_bill' if estimated is not None else 'unknown_reservation_held',elapsed_seconds=time.perf_counter()-call_start,response_excerpt=text[:2000],raw_text=text,raw_response=response,resolved_model=response.get('modelVersion') or response.get('model'),evaluation=evaluation)
                    if kind in ('synthetic_invoice','blurred_invoice'):steps['invoice']=dict(steps[kind],scope='synthetic_multi_page')
                    if not passed:break
            store.save_tests(company,profile_id,model,marked_steps())
        details=dict(steps=steps,requests=requests,actor=actor,approved=True,provider=profile['kind'],model=model,budget_group=budget_group,estimated_usd=str(spent) if not uncertain else None,known_estimated_usd=str(spent),uncertain_reservation_usd=str(uncertain),elapsed_seconds=time.perf_counter()-start,scope='metadata_only' if mode=='discover' else 'synthetic_only',simulated=bool(getattr(transport,'simulated',False)),financial_invoice_uploaded=False)
        store.finish(ident,'completed',details,spent+uncertain);return details
    except BaseException as exc:
        for key2,value in steps.items():
            if isinstance(value,dict) and value.get('status')=='running':value.update(status='failed_or_interrupted',error=safe_error(exc))
        if model and steps:store.save_tests(company,profile_id,model,marked_steps())
        if mode=='discover':
            if not verified_response:store.connection_failed(company,profile_id)
            store.status(company,profile_id,'模型列表验证未完成：'+safe_error(exc))
        details=dict(steps=steps,requests=requests,actor=actor,approved=True,provider=profile['kind'],model=model,budget_group=budget_group,simulated=bool(getattr(transport,'simulated',False)),known_estimated_usd=str(spent),uncertain_reservation_usd=str(uncertain),estimated_usd=None if uncertain else str(spent),elapsed_seconds=time.perf_counter()-start,error=safe_error(exc),scope='metadata_only' if mode=='discover' else 'synthetic_only',financial_invoice_uploaded=False)
        store.finish(ident,'interrupted_or_failed',details,spent+uncertain);raise

"""Authorized, company-scoped, real visual batch. Never modifies the PDF or OCR."""
import base64,gzip,hashlib,json,time,uuid
from datetime import datetime,timezone
from pathlib import Path
from types import SimpleNamespace
import pymupdf
from .batch_manifest import digest
from .ocr.pipeline import atomic_json
from .vision.schema import BASIC_FIELDS, normalize_result
from .vision.gemini import GeminiProvider,body_for,VisionError
from .vision.deepseek import DeepSeekProvider,from_gemini,unpack

VERSION='phase24-vision-1'

def utc():return datetime.now(timezone.utc).isoformat()

def model_plan(catalog,company):
    result=[]
    for kind in ('gemini','deepseek'):
        options=[]
        for profile in catalog.eligible_profiles(company):
            if profile['kind']!=kind:continue
            for model in catalog.models(company,profile['id']):
                try:catalog.require_model(company,profile['id'],model['id'])
                except ValueError:continue
                meta=json.loads(model['raw']);limit=meta.get('outputTokenLimit' if kind=='gemini' else 'max_output_tokens');input_limit=meta.get('inputTokenLimit' if kind=='gemini' else 'context_window')
                if type(limit) is int and limit>0 and type(input_limit) is int and input_limit>0:
                    options.append(dict(provider=kind,profile=profile['id'],model=model['id'],output_limit=limit,input_limit=input_limit))
        options.sort(key=lambda x:('flash' not in x['model'].lower(),x['model']))
        result.append(options[0] if options else dict(provider=kind,status='unavailable',reason='没有已验证且有官方技术上限的模型'))
    return result

def batch_id(company,manifest,plan,simulated=False):
    value=dict(company=str(company),root=manifest['root'],version=VERSION,simulated=simulated,files=[(r['relative_path'],r['sha256'],r['pages']) for r in manifest['files']],models=[{k:p.get(k) for k in ('provider','profile','model','status')} for p in plan])
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False).encode()).hexdigest()[:24]

def page_groups(pdf,expected_sha,cancelled=lambda:False):
    """Render in memory only, group consecutive pages under adapter payload limits."""
    if digest(Path(pdf))!=expected_sha:raise ValueError('源文件哈希发生变化')
    with pymupdf.open(pdf) as doc:
        if doc.needs_pass:raise ValueError('PDF 已加密')
        group=[];size=0
        for n,page in enumerate(doc,1):
            if cancelled():raise InterruptedError('已暂停')
            scale=min(200/72,2200/max(page.rect.width,page.rect.height))
            data=page.get_pixmap(matrix=pymupdf.Matrix(scale,scale),alpha=False).tobytes('png')
            encoded=base64.b64encode(data).decode('ascii');part=[{'text':f'Original PDF page {n}; normalized boxes must refer to that page.'},{'inlineData':{'mimeType':'image/png','data':encoded}}]
            if len(encoded)>16_000_000:raise ValueError('单页图像超过传输技术上限')
            if group and size+len(encoded)>16_000_000:
                yield group;group=[];size=0
            group.append((n,part));size+=len(encoded)
        if group:yield group

def request_body(group,model,max_output):
    parts=[part for _,page in group for part in page]
    body=body_for(parts,SimpleNamespace(model=model,max_output_tokens=max_output))
    fields=body['generationConfig']['responseJsonSchema']['properties']['fields']
    for key in ('purchase_order_no','discount_total','balance_due'):
        fields['properties'][key]=dict(fields['properties']['invoice_total']);fields['required'].append(key)
    body['contents'][0]['parts'][0]['text']+=' Extract purchase_order_no, discount_total and balance_due only when explicitly printed. Never infer them.'
    return body

def decode(kind,response):
    if kind=='deepseek':return unpack(response)
    candidate=response['candidates'][0]
    text=''.join(p.get('text','') for p in candidate.get('content',{}).get('parts',[]) if not p.get('thought'))
    return text,response.get('usageMetadata',{}),candidate.get('finishReason')=='STOP'

def safe_reason(exc):
    if isinstance(exc,VisionError) and str(exc).startswith('http_'):return str(exc)
    if isinstance(exc,InterruptedError):return 'paused'
    if isinstance(exc,ValueError) and str(exc) in ('missing_key','model_output_incomplete','源文件哈希发生变化','部分页面未完成','response_contains_credential','单页图像超过传输技术上限'):return str(exc)
    return type(exc).__name__

def run(manifest,company,output,catalog,vault,plan,approved,actor,cancelled=lambda:False,transport=None,progress=lambda _:None,retry_failed=False):
    if approved is not True or not actor.strip():raise ValueError('缺少明确的真实发票批次授权')
    if not manifest['complete'] or manifest['directory_errors']:raise ValueError('目录扫描不完整')
    root=Path(manifest['root']).resolve(strict=True);output=Path(output).resolve()
    from .scanner import validate_output
    validate_output(output,root)
    simulated=transport is not None
    ident=batch_id(company,manifest,plan,simulated);base=output/('company-'+hashlib.sha256(str(company).encode()).hexdigest()[:16])/'phase2a4-batches'/ident
    base.mkdir(parents=True,exist_ok=True);journal=base/'batch.json'
    if journal.exists():
        state=json.loads(journal.read_text(encoding='utf-8'))
        if state.get('id')!=ident:raise ValueError('批次身份不一致')
        for doc in state['files']:
            for result in doc['providers'].values():
                if result.get('status')=='running':result.update(status='indeterminate',error='请求中断，禁止自动重发')
                if result.get('status')=='paused' and all(c.get('state')=='completed' for c in result.get('calls',[])):result['status']='pending'
                if retry_failed and result.get('status') in ('failed','indeterminate'):
                    result['status']='pending';result['retry_authorized']=utc()
    else:
        state=dict(id=ident,company=str(company),root=str(root),version=VERSION,approved=True,actor=actor,created=utc(),models=plan,scope='all_original_pages',simulated=simulated,files=[])
        for row in manifest['files']:
            state['files'].append(dict(relative_path=row['relative_path'],source=row['source'],sha256=row['sha256'],pages=row['pages'],bytes=row['bytes'],page_types=row['page_types'],scan_status=row['status'],scan_error=row['error'],providers={p['provider']:dict(status='pending',calls=[]) for p in plan}))
    atomic_json(journal,state)
    for row in state['files']:
        if cancelled():break
        path=Path(row['source']).resolve(strict=False)
        if row['scan_status']=='failed' or not path.is_relative_to(root):
            for result in row['providers'].values():result.update(status='failed',error=row.get('scan_error') or '文件路径无效')
            atomic_json(journal,state);continue
        for model in plan:
            result=row['providers'][model['provider']]
            if result['status']!='pending':continue
            if cancelled():break
            if model.get('status')=='unavailable':result.update(status='unsupported',error=model['reason']);atomic_json(journal,state);continue
            try:
                catalog.require_model(company,model['profile'],model['model'])
                if catalog.profile(company,model['profile'])['kind']!=model['provider']:raise ValueError('平台不一致')
                secret=vault.get(company,model['profile'])
                if not secret:raise ValueError('missing_key')
                if digest(path)!=row['sha256']:raise ValueError('源文件哈希发生变化')
                groups=page_groups(path,row['sha256'],cancelled);files=[];pages_completed=[]
                for group in groups:
                    if cancelled():raise InterruptedError('已暂停')
                    pages=[n for n,_ in group];body=request_body(group,model['model'],model['output_limit'])
                    saved=next((c for c in reversed(result['calls']) if c.get('state')=='completed' and c.get('pages')==pages and c.get('candidate') and Path(c['candidate']).is_file()),None)
                    if saved:
                        files.append(saved['candidate']);pages_completed.extend(pages);continue
                    catalog.require_model(company,model['profile'],model['model'])
                    if digest(path)!=row['sha256']:raise ValueError('源文件哈希发生变化')
                    if model['provider']=='deepseek':body=from_gemini(body,model['model'])
                    call=dict(id=uuid.uuid4().hex,pages=pages,started=utc(),state='sending',input_type='page_images',usage=None,estimated_usd=None)
                    result['status']='running';result['calls'].append(call);atomic_json(journal,state);progress(dict(file=row['relative_path'],provider=model['provider'],pages=pages,state='sending'))
                    start=time.perf_counter()
                    if transport:response=transport(model['provider'],model['model'],body,secret)
                    elif model['provider']=='gemini':response=GeminiProvider().post(model['model'],'generateContent',body,secret)
                    else:response=DeepSeekProvider().post(model['model'],body,secret)
                    if secret in json.dumps(response,ensure_ascii=False):raise ValueError('response_contains_credential')
                    raw=base/'raw'/f"{call['id']}.json.gz";raw.parent.mkdir(parents=True,exist_ok=True)
                    with gzip.open(raw,'wt',encoding='utf-8') as stream:json.dump(response,stream,ensure_ascii=False)
                    text,usage,finished=decode(model['provider'],response);call.update(elapsed_seconds=time.perf_counter()-start,usage=usage,raw_response=str(raw),state='received',finished=finished)
                    if not finished:raise ValueError('model_output_incomplete')
                    payload=json.loads(text);extras={k:payload.get('fields',{}).get(k) for k in ('purchase_order_no','discount_total','balance_due')}
                    basic={k:payload['fields'][k] for k in BASIC_FIELDS}
                    normalized=normalize_result(dict(fields=basic,items=payload['items']),company,row['sha256'],row['pages'],model['provider'],model['model'])
                    from .vision.transfer import restrict
                    restrict(normalized,dict(pages=pages,regions={},input_type='images'))
                    normalized.update(source_pdf=str(path),selected_pages=pages,extra_field_candidates=extras,raw_response_gzip=str(raw),usage=usage,confirmed=False,simulated=simulated,erp_write=False,estimated_cost_usd=None)
                    candidate=base/'candidates'/f"{call['id']}.json";atomic_json(candidate,normalized)
                    call.update(state='completed',candidate=str(candidate),item_candidates=len(normalized['items']));files.append(str(candidate));pages_completed.extend(pages);atomic_json(journal,state)
                if pages_completed!=list(range(1,row['pages']+1)):raise ValueError('部分页面未完成')
                result.update(status='needs_review',candidate_files=files,pages_completed=pages_completed,finished=utc())
            except BaseException as exc:
                if result['calls'] and result['calls'][-1]['state']=='sending':result['calls'][-1].update(state='indeterminate',error=safe_reason(exc))
                result.update(status='paused' if isinstance(exc,InterruptedError) else 'failed',error=safe_reason(exc),finished=utc())
            atomic_json(journal,state);progress(dict(file=row['relative_path'],provider=model['provider'],state=result['status']))
    state['updated']=utc();state['cancelled']=bool(cancelled());atomic_json(journal,state)
    return journal,state

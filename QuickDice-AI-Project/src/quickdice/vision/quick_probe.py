"""Explicit bounded SYNTHETIC verification. No prices, files, retries or dollar guarantee."""
import base64,json,re,time
from io import BytesIO
MAX_REQUESTS=4
MAX_OUTPUT=512
STAGES=('accessible','text','image','structured')

def recover_interrupted(store,company,profile,model):
    """Called only after this UI's worker exits without a final response; never retries."""
    for record in store.records(company):
        if record['profile']!=profile or record['model']!=model or record['mode']!='quick':continue
        if record['state'] not in ('authorized','running'):return
        detail=json.loads(record['details'])
        for value in detail.get('steps',{}).values():
            if value.get('status')=='running':value.update(status='failed_or_interrupted',reason='cancelled')
        detail.update(error='cancelled',estimated_usd=None,cost_status='unknown_no_dollar_guarantee')
        store.save_tests(company,profile,model,detail.get('steps',{}));store.finish(record['id'],'interrupted_or_failed',detail,'0');return


def bounded_body(kind,model):
    from .model_catalog import synthetic_body
    # Structured test also checks the existing minimum invoice requirement, in the SAME call.
    body=synthetic_body('invoice' if kind=='structured' else kind,model,MAX_OUTPUT)
    if kind=='structured':
        from PIL import Image,ImageDraw,ImageFont
        image=Image.new('RGB',(640,200),'white');draw=ImageDraw.Draw(image)
        try:font=ImageFont.truetype('arial.ttf',24)
        except OSError:font=ImageFont.load_default(size=24)
        draw.multiline_text((16,15),'SYNTHETIC ONLY - NOT A BUSINESS INVOICE\nInvoice No: SYNTHETIC-001\nInvoice Total: 12.34 SAR',font=font,fill='black',spacing=14)
        buffer=BytesIO();image.save(buffer,format='PNG');body['contents'][0]['parts'][1]['inlineData']['data']=base64.b64encode(buffer.getvalue()).decode()
    validate_body(body)
    return body


def validate_body(body):
    from PIL import Image
    generation=body['generationConfig']
    if generation['maxOutputTokens']!=MAX_OUTPUT or generation.get('candidateCount',1)!=1:raise ValueError('快速验证输出限制无效')
    parts=body['contents'][0]['parts'];texts=[];images=0
    if len(body['contents'])!=1 or len(parts)>3:raise ValueError('快速验证输入超限')
    for part in parts:
        if set(part)=={'text'}:texts.append(part['text'])
        elif set(part)=={'inlineData'}:
            images+=1;data=part['inlineData']
            if data['mimeType']!='image/png':raise ValueError('快速验证只接受内置合成图片')
            raw=base64.b64decode(data['data'],validate=True)
            if len(raw)>200_000:raise ValueError('快速验证图片超限')
            with Image.open(BytesIO(raw)) as image:
                if image.width>640 or image.height>240:raise ValueError('快速验证图片尺寸超限')
        else:raise ValueError('快速验证输入类型无效')
    if images>1 or len('\n'.join(texts).encode())>2048:raise ValueError('快速验证输入超限')
    return True


def run(store,vault,company,profile_id,model,actor,approved,transport=None,cancelled=None,progress=None):
    from .model_catalog import ModelTransport,declared_model,safe_error
    from .gemini import VisionError
    if not approved or not actor.strip():raise ValueError('需明确授权快速验证')
    profile=store.profile(company,profile_id)
    if profile['kind'] not in ('gemini','deepseek'):raise ValueError('此平台尚未适配')
    if not re.fullmatch(r'[A-Za-z0-9._-]{1,120}',model):raise ValueError('模型 ID 无效')
    if not any(m['id']==model for m in store.models(company,profile_id)):raise ValueError('请先选择当前平台已发现的模型')
    transport=transport or ModelTransport();cancelled=cancelled or (lambda:False);progress=progress or (lambda *_:None)
    simulated=bool(getattr(transport,'simulated',False));ident=store.experiment(company,profile_id,model,'quick',20,'0')
    steps={key:dict(status='not_tested',simulated=simulated) for key in ('credentials',*STAGES,'invoice')}
    requests=0;started=time.perf_counter()
    def details():return dict(steps=steps,requests=requests,actor=actor,approved=True,provider=profile['kind'],model=model,mode='quick',scope='synthetic_only',simulated=simulated,estimated_usd=None,cost_status='unknown_no_dollar_guarantee',policy='bounded_requests_not_usd_budget',max_requests=MAX_REQUESTS,max_output_tokens=MAX_OUTPUT,max_total_output_tokens=3*MAX_OUTPUT,elapsed_seconds=time.perf_counter()-started,financial_invoice_uploaded=False)
    def save(state='running'):
        store.save_tests(company,profile_id,model,steps);store.finish(ident,state,details(),'0')
    def emit(kind,state):
        steps[kind].update(status=state);save();progress(kind,state)
    def check():
        nonlocal requests
        if cancelled():raise InterruptedError()
        if requests>=MAX_REQUESTS:raise ValueError('请求次数上限，未发送后续测试')
        requests+=1;save()
    save('authorized');secret=None
    try:
        emit('credentials','running');secret=vault.get(company,profile_id)
        if not secret:raise ValueError('missing_key')
        emit('accessible','running');check();meta=transport.get(profile['kind'],model,secret)
        if secret in json.dumps(meta):raise VisionError('response_contains_credential')
        if profile['kind']=='deepseek':meta=next((m for m in meta.get('data',[]) if m.get('id')==model),None)
        if not isinstance(meta,dict):raise ValueError('model_not_accessible')
        mid,label,inputs=declared_model(meta,profile['kind'])
        if mid!=model:raise ValueError('model_not_accessible')
        store.upsert(company,profile_id,model,label,inputs,meta);store.verified(company,profile_id,simulated)
        emit('credentials','passed');emit('accessible','passed')
        cap=meta.get('outputTokenLimit' if profile['kind']=='gemini' else 'max_output_tokens')
        if type(cap) is int and cap<MAX_OUTPUT:raise ValueError('model_output_limit')
        for kind in ('text','image','structured'):
            emit(kind,'running');body=bounded_body(kind,model);check();call_start=time.perf_counter()
            try:
                response=transport.generate_for(profile['kind'],model,body,secret) if hasattr(transport,'generate_for') else transport.generate(model,body,secret)
                if secret in json.dumps(response):raise VisionError('response_contains_credential')
                if profile['kind']=='deepseek':
                    from .deepseek import unpack
                    text,usage,finished=unpack(response)
                else:
                    candidate=response.get('candidates',[{}])[0];text=''.join(p.get('text','') for p in candidate.get('content',{}).get('parts',[]) if not p.get('thought'));usage=response.get('usageMetadata',{});finished=candidate.get('finishReason')=='STOP'
                try:
                    if kind=='text':passed=finished and text.strip()=='READY'
                    elif kind=='image':passed=finished and text.strip()=='7'
                    else:
                        # 金额可能带货币单位：实测 gemini-2.5-flash 返回的是
                        # {"invoice_total": "12.34 SAR"}，而这里原来要求整串等于 "12.34"，
                        # 于是一次完全正确的识别被判 content_check_failed，
                        # 连带「设为默认模型」不可点、AI 识别被整个拦住（2026-11-20 定位）。
                        # 改成比数值，忽略货币符号与空格。
                        import re as _re
                        got=json.loads(text)
                        amount=_re.search(r'-?\d+(?:\.\d+)?',str(got.get('invoice_total',''))) if isinstance(got,dict) else None
                        passed=bool(finished and isinstance(got,dict)
                                    and str(got.get('invoice_no','')).strip()=='SYNTHETIC-001'
                                    and amount and abs(float(amount.group())-12.34)<1e-9)
                except (ValueError,TypeError,AttributeError):passed=False
                steps[kind].update(status='passed' if passed else 'failed',reason=None if passed else 'content_check_failed',raw_text=text,raw_response=response,usage=usage,estimated_usd=None,elapsed_seconds=time.perf_counter()-call_start,input_type='text' if kind=='text' else 'synthetic_image',simulated=simulated)
                if kind=='structured':steps['invoice']=dict(steps[kind],same_request='structured',scope='minimum_synthetic_invoice',minimum_fields=['invoice_no','invoice_total'])
                save();progress(kind,steps[kind]['status'])
            except InterruptedError:raise
            except Exception as exc:
                reason=safe_error(exc);steps[kind].update(status='failed',reason=reason,elapsed_seconds=time.perf_counter()-call_start,estimated_usd=None);save();progress(kind,'failed')
                if reason in ('http_401','http_403','http_429','transport_or_json_failure'):break
        result=details();result['all_passed']=all(steps[k]['status']=='passed' for k in ('credentials',*STAGES))
        store.save_tests(company,profile_id,model,steps);store.finish(ident,'completed' if result['all_passed'] else 'partial_or_failed',result,'0');return result
    except BaseException as exc:
        reason='missing_key' if str(exc)=='missing_key' else 'model_not_accessible' if str(exc)=='model_not_accessible' else 'cancelled' if isinstance(exc,InterruptedError) else safe_error(exc)
        for value in steps.values():
            if value['status']=='running':value.update(status='cancelled' if isinstance(exc,InterruptedError) else 'failed',reason=reason)
        save('interrupted_or_failed');record=details();record['error']=reason;store.finish(ident,'interrupted_or_failed',record,'0');raise ValueError(reason) from None

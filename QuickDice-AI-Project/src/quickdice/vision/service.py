"""Explicit single-document experiment. No automatic provider routing or ERP writes."""
from decimal import Decimal
import base64,hashlib,json,time
from pathlib import Path
from .config import money
from .gemini import GeminiProvider,body_for
from .schema import normalize_result,PROMPT_VERSION,output_schema
from ..ocr.pipeline import atomic_json


def manifest(document,company):
    if document.get('simulated') or str(document['company_id'])!=str(company):raise ValueError('真实视觉实验只接收当前公司的真实 PDF')
    pdf=Path(document['source_pdf']).resolve(strict=True)
    digest=hashlib.sha256(pdf.read_bytes()).hexdigest()
    if digest!=document['sha256']:raise ValueError('原 PDF SHA-256 与当前识别结果不一致')
    import pymupdf as fitz
    with fitz.open(pdf) as doc:
        if doc.needs_pass or not 1<=len(doc)<=30:raise ValueError('视觉实验暂限 1–30 页可读取 PDF')
        pages=list(range(1,len(doc)+1))
    return dict(pdf=str(pdf),sha256=digest,company=str(company),pages=pages)


def render_parts(info,document,config,cancelled,scope=None):
    import pymupdf as fitz
    parts=[];total=0
    selected=scope['pages'] if scope else info['pages'];regions=scope['regions'] if scope else {}
    with fitz.open(info['pdf']) as pdf:
        if scope and scope['input_type']=='pdf':
            subset=fitz.open()
            for number in selected:subset.insert_pdf(pdf,from_page=number-1,to_page=number-1)
            data=subset.tobytes();subset.close()
            if len(data)>12_000_000:raise ValueError('已选择 PDF 页超过内联安全限额')
            if hashlib.sha256(Path(info['pdf']).read_bytes()).hexdigest()!=info['sha256']:raise ValueError('原 PDF 已变化，停止发送')
            return [dict(text=f'PDF input page order maps to ORIGINAL page numbers {selected}. Use original page numbers in evidence.'),dict(inlineData=dict(mimeType='application/pdf',data=base64.b64encode(data).decode()))]
        for i,page in enumerate(pdf):
            if i+1 not in selected:continue
            if cancelled():raise InterruptedError('已取消；未继续发送')
            scale=min(200/72,2200/max(page.rect.width,page.rect.height))
            region=regions.get(str(i+1));clip=fitz.Rect(region[0]*page.rect.width,region[1]*page.rect.height,region[2]*page.rect.width,region[3]*page.rect.height) if region else None
            image=page.get_pixmap(matrix=fitz.Matrix(scale,scale),clip=clip,alpha=False).tobytes('png')
            total+=len(image)
            if total>12_000_000:raise ValueError('页面图像超过本地内联安全限额；没有自动改用 Files API')
            parts.extend([{'text':f'Original PDF page {i+1}; original normalized crop {region or [0,0,1,1]}. Evidence boxes must use original full-page coordinates.'},{'inlineData':{'mimeType':'image/png','data':base64.b64encode(image).decode('ascii')}}])
    if config.include_ocr:
        from .transfer import contained
        text='\n'.join(f"Page {p['number']}: "+' '.join(t['text'] for t in (p.get('tokens') or p.get('embedded',[])) if not regions.get(str(p['number'])) or contained(t['box'],regions[str(p['number'])])) for p in document['pages'] if p['number'] in selected)
        if len(text)>150000:raise ValueError('OCR 辅助内容超出实验限制，未截断后上传')
        parts.append({'text':'Optional UNVERIFIED OCR, not ground truth:\n'+text})
    if hashlib.sha256(Path(info['pdf']).read_bytes()).hexdigest()!=info['sha256']:raise ValueError('原 PDF 在准备过程中发生变化，停止发送')
    return parts


def cache_key(document,config,scope=None):
    auxiliary=[p.get('tokens') or p.get('embedded',[]) for p in document.get('pages',[])] if config.include_ocr else None
    return hashlib.sha256(json.dumps([document['sha256'],config.provider,config.model,config.include_ocr,auxiliary,
        config.max_output_tokens,PROMPT_VERSION,output_schema(),'render-selected-v2',config.profile,scope],sort_keys=True).encode()).hexdigest()


def route_advice(document):
    from ..ocr.schema import BASIC_FIELDS
    reasons=[]
    if any(document.get('fields',{}).get(k,{}).get('value') is None for k in BASIC_FIELDS):reasons.append('存在缺失字段')
    if not document.get('items'):reasons.append('尚无可靠商品行')
    if any(c.get('status') in ('suspicious','unresolved') for c in document.get('checks',[])):reasons.append('财务或结构诊断待核实')
    if any(p.get('kind')=='Low Quality PDF' for p in document.get('pages',[])):reasons.append('存在低质量页面')
    if any(f.get('status')=='candidate_conflict' for f in document.get('fields',{}).values()):reasons.append('候选冲突')
    return dict(local_first=True,vision_suggested=bool(reasons),reasons=reasons,automatic_cloud_call=False,experimental=True)


class VisionService:
    def __init__(self,ledger,vault,output,provider=None,cancelled=None):
        self.ledger=ledger;self.vault=vault;self.output=Path(output)
        self.provider=provider or GeminiProvider();self.cancelled=cancelled or (lambda:False)
        self.explicit_provider=provider is not None

    def run(self,document,company,batch,grant,scope=None):
        config=self.ledger.settings(company).validate(for_call=True)
        info=manifest(document,company)
        from .transfer import validate,restrict
        scope=validate(scope,info['pages']);selected=scope['pages'] if scope else info['pages']
        self.ledger.authorized(grant,company,info['sha256'],config,selected,scope)
        if not self.explicit_provider:
            from .deepseek import DeepSeekProvider
            self.provider=DeepSeekProvider() if config.provider=='deepseek' else GeminiProvider()
        if not getattr(self.provider,'simulated',False):
            from .model_catalog import CatalogStore
            catalog=CatalogStore(self.ledger.path.with_name('model-center.sqlite3'));profile=config.profile or config.provider
            catalog.require_model(company,profile,config.model)
            metadata=next(m for m in catalog.models(company,profile) if m['id']==config.model)
            cap=json.loads(metadata['raw']).get('outputTokenLimit' if config.provider=='gemini' else 'max_output_tokens')
            if type(cap) is int and config.max_output_tokens>cap:raise ValueError('输出 Tokens 超过已发现模型的上限')
            if catalog.profile(company,profile)['kind']!=config.provider:raise ValueError('模型平台与凭据配置不一致')
            if scope and scope['input_type']=='pdf' and (config.provider!='gemini' or json.loads(metadata['tests']).get('pdf',{}).get('status')!='passed'):raise ValueError('当前模型尚未真实验证原生 PDF 能力')
        key=cache_key(document,config,scope);cached=self.ledger.cache(company,key)
        if cached and cached.is_file():
            data=json.loads(cached.read_text('utf-8'))
            if (data.get('company_id'),data.get('sha256'),data.get('cache_key'))!=(str(company),info['sha256'],key):raise ValueError('缓存来源校验失败')
            if bool(data.get('simulated'))!=bool(getattr(self.provider,'simulated',False)):raise ValueError('模拟结果不能作为真实模型缓存')
            return cached,True
        secret=self.vault.get(company,config.profile or config.provider)
        if not secret:raise ValueError('未保存 API Key；没有发出请求')
        parts=render_parts(info,document,config,self.cancelled,scope);body=body_for(parts,config)
        if config.provider=='deepseek':
            from .deepseek import from_gemini
            body=from_gemini(body,config.model)
        if self.cancelled():raise InterruptedError('已取消')
        if self.ledger.settings(company).fingerprint()!=config.fingerprint():raise ValueError('配置已变化，未发送页面')
        self.ledger.authorized(grant,company,info['sha256'],config,selected,scope)
        start=time.perf_counter()
        if config.provider=='gemini':
            count_call=self.ledger.reserve(company,info['sha256'],batch,config,'count','0',info['pdf'])
            try:
                count=self.provider.count(config.model,body,secret)
                if type(count) is not int or count<1:raise ValueError('token_count_invalid')
                self.ledger.finish(count_call,'completed',time.perf_counter()-start,{'input_tokens_preflight':count})
            except BaseException:
                self.ledger.finish(count_call,'indeterminate',time.perf_counter()-start);raise
        else:
            meta=json.loads(metadata['raw']) if not getattr(self.provider,'simulated',False) else getattr(self.provider,'metadata',{})
            count=meta.get('context_window')
            if type(count) is not int or not 1<=count<=2_000_000:raise ValueError('缺少 DeepSeek 输入上限，无法保守预留预算')
        if self.cancelled():raise InterruptedError('已取消；token 预检已发生，未生成')
        reserve=(Decimal(count)*money(config.input_usd_per_million)+Decimal(config.max_output_tokens)*money(config.output_usd_per_million))/1_000_000
        call=self.ledger.reserve(company,info['sha256'],batch,config,'generate',reserve,info['pdf'])
        start=time.perf_counter()
        try:
            # Recheck saved switches/grant immediately before sending the paid request.
            if self.ledger.settings(company).fingerprint()!=config.fingerprint():raise ValueError('配置已变化，停止发送')
            self.ledger.authorized(grant,company,info['sha256'],config,selected,scope)
            if hashlib.sha256(Path(info['pdf']).read_bytes()).hexdigest()!=info['sha256']:raise ValueError('原 PDF 已变化，停止发送')
            raw,usage=self.provider.generate(config.model,body,secret)
            if secret in json.dumps([raw,usage],ensure_ascii=False):raise ValueError('response_contains_credential')
            elapsed=time.perf_counter()-start
            result=normalize_result(raw,company,info['sha256'],len(info['pages']),config.provider,config.model)
            restrict(result,scope)
            raw_response=usage.pop('_raw_response',None);raw_text=usage.pop('_raw_text',None)
            cost=None
            tokens=[usage.get(k) for k in ('promptTokenCount','candidatesTokenCount','thoughtsTokenCount')]
            # Missing usage remains unknown. Thinking is output usage, never quietly omitted.
            if all(type(t) is int and t>=0 for t in tokens):
                cost=(Decimal(tokens[0])*money(config.input_usd_per_million)+Decimal(tokens[1]+tokens[2])*money(config.output_usd_per_million))/1_000_000
            elif type(usage.get('totalTokenCount')) is int and type(usage.get('promptTokenCount')) is int and usage['totalTokenCount']>=usage['promptTokenCount']>=0:
                cost=(Decimal(usage['promptTokenCount'])*money(config.input_usd_per_million)+Decimal(usage['totalTokenCount']-usage['promptTokenCount'])*money(config.output_usd_per_million))/1_000_000
            result.update(source_pdf=info['pdf'],cache_key=key,mode='ocr_plus_vision' if config.include_ocr else 'vision_direct',
                simulated=bool(getattr(self.provider,'simulated',False)),
                page_count=len(info['pages']),usage=usage,elapsed_seconds=elapsed,estimated_cost_usd=str(cost) if cost is not None else None,
                cost_status='estimate_exceeds_reservation' if cost is not None and cost>reserve else 'tariff_estimate_not_invoice' if cost is not None else 'unknown_usage_reservation_held',reserved_usd=str(reserve),
                pricing=config.public(),grant=grant,transfer_scope=scope,selected_pages=selected,raw_model_output=raw,raw_response=raw_response,raw_text=raw_text,erp_write=False)
            output=self.output/('company-'+hashlib.sha256(str(company).encode()).hexdigest()[:16])/(key+'.json')
            atomic_json(output,result)
            self.ledger.cache(company,key,output)
            self.ledger.index_result(company,info['sha256'],key,config.provider,config.model,output)
            self.ledger.finish(call,'estimate_exceeded' if cost is not None and cost>reserve else 'completed' if cost is not None else 'usage_unknown',elapsed,usage,cost)
            return output,False
        except BaseException:
            self.ledger.finish(call,'indeterminate',time.perf_counter()-start)
            raise

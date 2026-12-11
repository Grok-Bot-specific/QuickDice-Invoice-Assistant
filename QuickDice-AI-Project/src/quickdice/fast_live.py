"""One authorized AI-first batch with hash-bound resume and no implicit retries."""
import gzip, hashlib, json, time
from pathlib import Path
from .fast_ai import cache_identity,prepare_input,validate_response
from .ocr.pipeline import atomic_json
from .vision.gemini import GeminiProvider,VisionError
from .vision.deepseek import DeepSeekProvider,from_gemini

def _cell(value,page=None):
    return dict(value=value,page=page,source='vision_ai_candidate',status='source_missing',confirmed=False,evidence=[])

def normalize(payload,company,sha,model,pages,simulated,provider='gemini'):
    items=[]
    for row in payload['items']:
        page=row.get('source_page');original=row.get('original_description');english=row.get('english_description')
        quantity=row.get('quantity');price=row.get('unit_price');amount=row.get('line_amount')
        # Whole-period service lines carry an amount but no quantity or unit price.
        if (quantity in (None,'')) and (price in (None,'')) and (amount not in (None,'')):
            quantity=1;price=amount
        values=dict(serial_no=row.get('source_row_no'),item_code=row.get('code'),description=english or original,
                    quantity=quantity,unit_price=price,uom=row.get('original_uom'),
                    unit=row.get('unit') or ('PCS' if quantity==1 else None),line_amount=row.get('line_amount'),vat=row.get('vat'))
        item={k:_cell(v,page) for k,v in values.items()};item['original_description']=_cell(original,page);item['english_description']=_cell(english,page)
        items.append(item)
    return dict(company_id=str(company),sha256=sha,provider=provider,model=model,selected_pages=pages,items=items,fields={},
                simulated=simulated,confirmed=False,status='needs_review',erp_write=False)

RETRY_DELAYS=(5,20,45)
# 判定"每日配额耗尽"的关键词：免费层 gemini-2.5-flash 是 20 请求/天，
# 用尽后重试只会等 70 秒再拿到同一个错误，必须直接停手并提示换 key/换模型。
DAILY_QUOTA_MARKERS=('per day','per_day','daily','requests per day','perday')

def _generate_with_retry(*,transport,prepared,secret,model,cancelled,record,journal,state,provider_kind='gemini'):
    """调一次模型；每分钟限流（429）/ 过载（503）/ 传输失败按 5s→20s→45s 退避重试。

    原来 429 一次就把 circuit_error 置上、后面所有票直接 blocked_provider，
    网络一抖或限流一下整批就废（2026-11-20 实测：7 张票只成功 2 张）。
    每日配额耗尽退避无用，直接抛出，交给调用方熔断。
    provider_kind 决定走哪家：gemini 收原生 Gemini body，deepseek 需要先转成
    OpenAI 兼容多模态 body（图片，不支持 PDF 直传）。
    """
    last=None
    for delay in (0,)+RETRY_DELAYS:
        if delay:
            if cancelled():raise VisionError('cancelled')
            time.sleep(delay)
        try:
            started=time.monotonic()
            if transport:payload,usage=transport(prepared['body'],secret)
            elif provider_kind=='deepseek':
                payload,usage=DeepSeekProvider().generate(model,from_gemini(prepared['body'],model),secret)
            else:payload,usage=GeminiProvider().generate(model,prepared['body'],secret)
            return payload,usage,time.monotonic()-started
        except VisionError as exc:
            code=str(exc);detail=str(getattr(exc,'detail','') or '')
            record['last_error']=code
            if detail:record['last_error_detail']=detail
            atomic_json(journal,state)
            if code not in ('http_429','http_503','transport_or_json_failure'):raise
            if any(marker in detail.lower() for marker in DAILY_QUOTA_MARKERS):raise
            last=exc
    raise last

def run(*,manifest,company,output_root,reference_root,template,profile,model,capabilities,output_limit,prompt,rule_fingerprint,vault,authorized,actor,local_results,transport=None,cancelled=lambda:False,progress=lambda _:None,mapping_confirmed=False,extraction_only=False,provider='gemini',fresh=False):
    # fresh=True（「再次识别」）：本批每张票都真的重新请求模型，新结果覆盖旧结果。
    # 原来已识别的票一律复用缓存，「再次识别」实际拿到的还是旧数据（2026-11-22 用户要求：再次识别要覆盖旧数据）。
    from .scanner import validate_output
    from .fast_draft import write_draft
    if authorized is not True or not actor.strip():raise ValueError('未获得明确批次授权')
    if not manifest.get('complete') or manifest.get('directory_errors'):raise ValueError('发票目录扫描不完整')
    root=Path(manifest['root']).resolve(strict=True);output=validate_output(Path(output_root),root,Path(reference_root) if reference_root else None)
    simulated=transport is not None
    batch_key=hashlib.sha256(json.dumps([str(company),str(root),provider,model,hashlib.sha256(prompt.encode('utf8')).hexdigest(),rule_fingerprint,simulated],ensure_ascii=False).encode()).hexdigest()[:24]
    base=output/('company-'+hashlib.sha256(str(company).encode()).hexdigest()[:16])/'phase2ba3-ai'/batch_key;base.mkdir(parents=True,exist_ok=True)
    journal=base/'batch.json'
    state=json.loads(journal.read_text(encoding='utf8')) if journal.exists() else dict(id=batch_key,company=str(company),root=str(root),provider=provider,model=model,
        prompt_sha256=hashlib.sha256(prompt.encode('utf8')).hexdigest(),rule_fingerprint=rule_fingerprint,authorized=True,actor=actor,simulated=simulated,files={})
    if state.get('id')!=batch_key or state.get('simulated')!=simulated:raise ValueError('批次身份不一致')
    atomic_json(journal,state)
    seen_sha={};circuit_error=None
    for doc in manifest['files']:
        if cancelled():break
        if doc.get('sha256') and doc['sha256'] in seen_sha and seen_sha[doc['sha256']]!=doc['relative_path']:
            duplicate_key='duplicate-'+hashlib.sha256(doc['relative_path'].encode('utf8')).hexdigest()
            state['files'].setdefault(duplicate_key,dict(relative_path=doc['relative_path'],source=doc['source'],sha256=doc['sha256'],pages=doc.get('pages'),status='duplicate_needs_review',error='同内容文件位于另一相对路径；未重复付费调用'))
            atomic_json(journal,state);continue
        if doc.get('sha256'):seen_sha[doc['sha256']]=doc['relative_path']
        key=cache_identity(company,doc.get('sha256'),provider,model,prompt,rule_fingerprint) if doc.get('sha256') else 'failed-'+hashlib.sha256(doc['relative_path'].encode('utf8')).hexdigest()
        record=state['files'].setdefault(key,dict(relative_path=doc['relative_path'],source=doc['source'],sha256=doc.get('sha256'),pages=doc.get('pages'),status='pending',attempts=0))
        if circuit_error and record['status']=='pending':
            record.update(status='blocked_provider',error=circuit_error);atomic_json(journal,state);continue
        if record['status']=='in_flight':record.update(status='indeterminate',error='上次请求状态不明，禁止自动重发');atomic_json(journal,state)
        if fresh and record['status'] in ('extracted','draft_not_importable','indeterminate'):
            # 用户明确点了「再次识别」= 授权重新付费请求；旧结果留在磁盘，成功后被新结果覆盖
            record.update(status='pending',error=None,previous_result=record.get('result'));atomic_json(journal,state)
        if record['status'] in ('extracted','draft_not_importable'):
            try:
                saved=json.loads(Path(record['result']).read_text(encoding='utf8'))
                if saved['identity']!=key or saved['candidate']['sha256']!=doc['sha256'] or saved.get('simulated')!=simulated:raise ValueError('缓存身份错误')
                if extraction_only:
                    record['ai_reused']=True;atomic_json(journal,state);continue
                old=record.get('draft') or {};existing=Path(old['output']) if old.get('output') else None
                if existing and existing.exists() and hashlib.sha256(existing.read_bytes()).hexdigest()!=old.get('output_sha256'):raise ValueError('已生成草稿内容被修改')
                draft=write_draft(company=company,invoice_root=root,output_root=output,reference_root=reference_root,template=template,source=doc['source'],candidate=saved['candidate'],local=local_results.get((doc['relative_path'],doc['sha256'])),allow_synthetic=simulated,prompt_version='ai-first-prompt-v1',new_request=not simulated,mapping_confirmed=mapping_confirmed)
                record.update(status='draft_not_importable',draft=draft,ai_reused=True);atomic_json(journal,state)
            except (OSError,ValueError,KeyError,TypeError):record.update(status='failed',error='cache_or_draft_integrity');atomic_json(journal,state)
            continue
        # failed / blocked_provider 允许重试：否则一次网络抖动或配额超限
        # 就会让该票永久卡在失败状态，后续重跑全部被这一行短路。
        # in_flight / indeterminate 仍不自动重发（避免重复计费）。
        if record['status'] in ('failed', 'blocked_provider'):
            record.update(status='pending', error=None)
        if record['status'] not in ('pending',):continue
        if doc.get('status')=='failed':record.update(status='failed',error='PDF 扫描失败');atomic_json(journal,state);continue
        try:
            prepared=prepare_input(pdf=doc['source'],root=root,company=company,expected_company=company,expected_sha=doc['sha256'],provider=provider,model=model,capabilities=capabilities,authorized=True,prompt=prompt,output_limit=output_limit)
            secret=vault.get(str(company),profile)
            if not secret:
                import os as _os
                if _os.environ.get('QUICKDICE_DEBUG_AI'):
                    print(f'[debug] vault={type(vault).__name__} data={getattr(vault,"data",None)} company={company!r} profile={profile!r}', flush=True)
                raise ValueError('missing_key')
            record.update(status='in_flight',attempts=record['attempts']+1,input_type=prepared['mode'],selected_pages=prepared['pages']);atomic_json(journal,state)
            payload,usage,elapsed=_generate_with_retry(transport=transport,prepared=prepared,secret=secret,model=model,cancelled=cancelled,record=record,journal=journal,state=state,provider_kind=provider)
            raw=usage.pop('_raw_response',None);raw_text=usage.pop('_raw_text',None)
            if secret and (secret in json.dumps(payload,ensure_ascii=False) or (raw is not None and secret in json.dumps(raw,ensure_ascii=False)) or (raw_text is not None and secret in raw_text)):
                raise ValueError('response_contains_credential')
            if raw is not None:
                raw_path=base/(key+'.response.json.gz')
                # 'xt' 是独占创建，重识别（force）时旧缓存已存在会 FileExistsError，
                # 整张票直接判失败（2026-11-21 实测）。这里先删再写。
                if raw_path.exists():
                    try:raw_path.unlink()
                    except OSError:pass
                with gzip.open(raw_path,'xt',encoding='utf8') as stream:json.dump(raw,stream,ensure_ascii=False)
                record['raw_response']=str(raw_path)
            validate_response(payload,len(prepared['pages']))
            candidate=normalize(payload,company,doc['sha256'],model,prepared['pages'],simulated,provider)
            result_path=base/(key+'.extraction.json');atomic_json(result_path,dict(identity=key,original_model_output=payload,candidate=candidate,usage=usage,simulated=simulated))
            record.update(status='extracted',result=str(result_path),usage=usage,cost='unknown',elapsed_seconds=elapsed,simulated=simulated);atomic_json(journal,state)
            if extraction_only:
                progress(dict(file=doc['relative_path'],status='extracted'));continue
            local=local_results.get((doc['relative_path'],doc['sha256']))
            draft=write_draft(company=company,invoice_root=root,output_root=output,reference_root=reference_root,template=template,source=doc['source'],candidate=candidate,local=local,allow_synthetic=simulated,prompt_version='ai-first-prompt-v1',new_request=not simulated,mapping_confirmed=mapping_confirmed)
            record.update(status='draft_not_importable',draft=draft);atomic_json(journal,state)
            progress(dict(file=doc['relative_path'],status=record['status']))
        except Exception as exc:
            # Never include provider text or credentials in exception records.
            safe=('missing_key','response_contains_credential','请求超出适配器上限；尚未实现安全分组')
            reason=str(exc) if (isinstance(exc,ValueError) and str(exc) in safe) or (isinstance(exc,VisionError) and str(exc) in ('http_400','http_401','http_403','http_429','http_503')) else type(exc).__name__
            import os as _os
            if _os.environ.get('QUICKDICE_DEBUG_AI'):
                try:(base/'last-error.txt').write_text(str(exc)[:800],encoding='utf8')
                except Exception:pass
            if reason in ('missing_key','http_400','http_401','http_403','http_429','http_503'):circuit_error=reason
            record.update(status='failed',error=reason);atomic_json(journal,state);progress(dict(file=doc['relative_path'],status='failed',reason=reason))
    return journal,state

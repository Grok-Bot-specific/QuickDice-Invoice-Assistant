"""UI and CLI share the same authorized full-folder AI → seven-field export."""
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
import json,re,sqlite3
from PySide6.QtCore import QLockFile
from .batch_manifest import scan
from .fast_live import run
from .fast_official import export_printed
from .fast_draft import write_draft
from .fast_prompt import PROMPT
from .ocr.pipeline import atomic_json
from .relocation import OLD_ROOT,relocated
from .vision.credentials import WindowsVault

def choose_model(data,company):
    """选一个可用的视觉模型，返回 dict（含 provider / profile / model / capabilities）。

    两个关键行为：
      1. 配置页里"应用"过的模型优先（default_models），用户切到 DeepSeek 就该走 DeepSeek，
         原来 SQL 写死 p.kind='gemini'，切了也不生效（2026-11-20 实测）。
      2. 输出上限兼容两种平台字段：Gemini 是 outputTokenLimit，DeepSeek 是 max_output_tokens。
    """
    path=Path(data)/'model-center.sqlite3'
    with sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True) as db:
        db.row_factory=sqlite3.Row
        rows=list(db.execute("SELECT m.profile,m.id,m.tests,m.raw,s.applied,s.verification_kind,p.kind FROM models m JOIN platform_setup s ON s.company=m.company AND s.profile=m.profile JOIN platforms p ON p.company=m.company AND p.id=m.profile WHERE m.company=? AND p.kind IN ('gemini','deepseek')",(str(company),)))
        default=db.execute("SELECT profile,model FROM default_models WHERE company=?",(str(company),)).fetchone()
    eligible=[]
    for r in rows:
        tests=json.loads(r['tests']);meta=json.loads(r['raw'])
        if not r['applied'] or r['verification_kind']!='real':continue
        if not all(tests.get(k,{}).get('status')=='passed' and not tests[k].get('simulated') for k in ('accessible','text','image','structured')):continue
        limit=meta.get('outputTokenLimit')
        if type(limit) is not int or limit<1:limit=meta.get('max_output_tokens')
        if type(limit) is not int or limit<1:continue
        # 一次性把几十万 token 当上限没有意义，发票明细用不到，反而容易触发参数拒绝。
        limit=min(limit,32768)
        pdf=tests.get('pdf',{}).get('status')=='passed' and not tests.get('pdf',{}).get('simulated')
        eligible.append(dict(profile=r['profile'],provider=r['kind'],model=r['id'],output_limit=limit,
                             capabilities={'native_pdf':pdf,'image':True}))
    if not eligible:raise ValueError('请先在配置 Agent 验证并应用 Gemini / DeepSeek 视觉模型')
    if default:
        chosen=next((x for x in eligible if x['profile']==default['profile'] and x['model']==default['model']),None)
        if chosen:return chosen
    eligible.sort(key=lambda x:('flash' not in x['model'].casefold(),x['model']))
    return eligible[0]

class ProjectVault:
    def __init__(self,data):self.data=Path(data)
    def get(self,company,profile):
        # Credential namespaces are derived from the workspace string, so the
        # same folder registered as "data" and as an absolute path holds two
        # different entries. Prefer the short relative form first, then the
        # value exactly as configured.
        candidates=[self.data,Path('data'),self.data.resolve()]
        from .paths import DATA_DIR
        if self.data.resolve()==Path(DATA_DIR).resolve():
            # 搬家前（旧 D 盘）存的 Key 只做备用：以前它排第一，界面里换了新 Key 也不生效
            # （2026-12-03 查出两处存的不是同一个；两处都实测可用）。
            candidates.append(Path(OLD_ROOT/'data'))
        seen=[]
        for candidate in candidates:
            key=str(candidate)
            if key in seen:continue
            seen.append(key)
            try:
                value=WindowsVault(candidate).get(str(company),profile)
            except Exception:
                continue
            if value:return value
        return None

def local_cache(project,company,manifest):
    result={};wanted={(f['relative_path'],f.get('sha256')) for f in manifest['files']}
    path=Path(project)/'docs/phase2a4/LIVE-INDEX.json'
    if path.exists():
        old=json.loads(path.read_text(encoding='utf8'))
        if str(old.get('company'))==str(company):
            for r in old.get('files',[]):
                key=(r.get('relative_path'),r.get('sha256'))
                if key not in wanted:continue
                try:
                    doc=json.loads(relocated(r['local_path']).read_text(encoding='utf8'))
                    if str(doc.get('company_id'))==str(company) and doc.get('sha256')==key[1]:result[key]=doc
                except (OSError,ValueError,KeyError):pass
    return result

def _key_snapshot(payload: dict) -> dict:
    """复验用：只取能互相核对的关键字段，不做任何推断。"""
    info = payload.get("invoice_info") or {}
    supplier = payload.get("supplier_info") or {}
    totals = payload.get("totals") or {}
    return {
        "invoice_no": str(info.get("supplier_invoice_no") or "").strip().upper(),
        "invoice_date": str(info.get("invoice_date") or "").strip(),
        "supplier_vat": re.sub(r"\D", "", str(supplier.get("supplier_vat_number") or "")),
        "total": str(totals.get("invoice_total") or "").strip(),
        "lines": len(payload.get("items") or []),
    }


VERIFY_LABELS = {
    "invoice_no": "发票号",
    "invoice_date": "发票日期",
    "supplier_vat": "供应商VAT",
    "total": "含税合计",
    "lines": "明细行数",
}


def _norm_verify_date(value) -> str:
    """复验比日期只比「哪一天」：去掉时间、空格，统一成 YYYY-MM-DD；认不出就原样（去空格）比。
    2026-11-23 实测误报：'06-Oct-2026' vs '06-Oct-2026 11:20 AM'、'11-10-2026' vs '11 - 10 - 2026'。"""
    from datetime import datetime
    text = re.sub(r"\s+", "", str(value or ""))
    text = re.sub(r"(\d{1,2}:\d{2}(:\d{2})?(AM|PM)?)$", "", text, flags=re.I)
    for fmt in ("%d-%b-%Y", "%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y", "%Y/%m/%d", "%d.%m.%Y", "%d%b%Y"):
        try:
            return datetime.strptime(text, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return text.upper()


def _norm_verify_total(value) -> str:
    from decimal import Decimal, InvalidOperation
    text = re.sub(r"[^\d.\-]", "", str(value or ""))
    try:
        return str(Decimal(text).quantize(Decimal("0.01")))
    except (InvalidOperation, ValueError):
        return str(value or "").strip()


def _verify_compare(first: dict, second: dict) -> dict:
    """比两次独立读取的结果。返回 {agree, diff: [...文本], same_errors: [...]}
    只比内容不比写法：日期比哪一天、金额比数值（去千分位）。"""
    norm = {"invoice_date": _norm_verify_date, "total": _norm_verify_total}
    diff = []
    for key, label in VERIFY_LABELS.items():
        f = norm.get(key, lambda v: v)
        if f(first.get(key)) != f(second.get(key)):
            diff.append(f"{label} {first.get(key)!r} vs {second.get(key)!r}")
    return {"agree": not diff, "diff": diff}


def _read_suspect(payload: dict) -> list:
    """R-84：像是「没看清」造成的读取硬伤——两次读法一样也可能都看错（模糊票）。
    供应商 VAT 不是 15 位、首尾为 3；或 税前 + VAT ≠ 含税（差 > 0.05）。"""
    out = []
    vat = re.sub(r"\D", "", str((payload.get("supplier_info") or {}).get("supplier_vat_number") or ""))
    if vat and not re.fullmatch(r"3\d{13}3", vat):
        out.append(f"supplier VAT {vat} is not 15 digits starting and ending with 3")
    totals = payload.get("totals") or {}
    try:
        from decimal import Decimal
        net, tax, total = (Decimal(str(totals.get(k)).replace(",", "")) for k in ("amount_before_tax", "vat_amount", "invoice_total"))
        if abs(net + tax - total) > Decimal("0.05"):
            out.append(f"amount before tax {net} + VAT {tax} does not equal invoice total {total}")
    except Exception:
        pass
    return out


def _ticket_issue(snapshot: dict, company_vat: str) -> str:
    """票面本身有毛病（再读几次也改不了），用来和「识别错」区分开。

    目前只认一种最硬的：供应商 VAT 印成了本公司（买方）的号。
    2026-11-21 的 INV/2026/04595 就是这种，连读两次、人工看图都是同一个错号。
    """
    buyer = re.sub(r"\D", "", str(company_vat or ""))
    if buyer and snapshot.get("supplier_vat") == buyer:
        return "票面供应商VAT等于本公司VAT"
    return ""


INVOICE_NO_CHECK_PROMPT = (
    '\nINVOICE NUMBER CHECK (one attempt only): the printed supplier invoice number was read as "{recognized}", '
    'but the PDF file name says "{filename}". They differ. Look again ONLY at the printed supplier invoice number '
    'on the document and transcribe it exactly, character by character, including every leading or trailing letter '
    '(for example a final I, L, 1 or O), hyphens and slashes. Do not copy either candidate unless it is exactly what '
    'is printed. Return the same schema.')


def _invoice_no_verdict(recognized: str, filename: str, face: str) -> str:
    """R-57：票号与文件名不一致时重读票面，判断是谁错了。

    filename_ok    重读票面 = 文件名 → 首次识别读错（如 2079363R 漏了末尾 I）
    filename_wrong 重读票面 = 首次识别 → 文件名写错
    unclear        两边都不是 / 没读到 → 人工看票面
    """
    from .erp.entrydata import norm_invoice_no
    face_key = norm_invoice_no(face)
    if face_key and face_key == norm_invoice_no(filename):
        return "filename_ok"
    if face_key and face_key == norm_invoice_no(recognized):
        return "filename_wrong"
    return "unclear"


def _progress_adapter(progress):
    """进度回调兼容两种签名：(done, total) 和 (done, total, detail)。

    后来加了第三个参数 detail，但默认回调和老调用方仍是 2 参数，
    一调就 TypeError（A7，test_phase2ba4_batch 4 项失败）。按签名决定传几个，不靠捕获 TypeError
    （捕获会把回调内部真正的 TypeError 也吞掉）。
    """
    import inspect
    try:
        params = inspect.signature(progress).parameters.values()
    except (TypeError, ValueError):
        return progress
    if any(p.kind is p.VAR_POSITIONAL for p in params):
        return progress
    positional = [p for p in params if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
    if len(positional) >= 3:
        return progress
    return lambda done, total, detail=None: progress(done, total)


def execute(*,store,company,config,manifest,selected,authorized,actor,stock_group=None,
            cancelled=lambda:False,progress=lambda *_:None,transport=None,vault=None,restrict_sha=None,force=False):
    if authorized is not True:raise ValueError('未授权本批云端传输')
    progress=_progress_adapter(progress)
    config=asdict(config) if not isinstance(config,dict) else dict(config)
    if Path(manifest['root']).resolve()!=Path(config['invoice_root']).resolve():raise ValueError('扫描范围与当前公司目录不一致')
    fresh=scan(config['invoice_root'])
    # 页数过多的发票直接跳过（2026-11-21 用户要求）：二三十页的扫描件识别要 5 分钟以上，
    # 还很容易撞 18MB 请求上限。整批跑完后把清单交给人工，不在自动流程里硬啃。
    LONG_PAGES=20
    long_docs=[f for f in manifest['files'] if int(f.get('pages') or 0)>=LONG_PAGES]
    if long_docs:
        try:
            from .paths import atomic_write_text
            atomic_write_text(Path(config['output_root'])/'skipped-long.json',
                              json.dumps([dict(path=f.get('relative_path'),pages=f.get('pages')) for f in long_docs],ensure_ascii=False,indent=2))
        except Exception:
            pass
        kept_files=[f for f in manifest['files'] if f not in long_docs]
        manifest=dict(manifest,files=kept_files,pdf_count=len(kept_files),page_count=sum(int(f.get('pages') or 0) for f in kept_files))
        fresh=dict(fresh,files=[f for f in fresh['files'] if f not in long_docs])
        progress(0,len(kept_files),f'跳过 {len(long_docs)} 张长票（≥{LONG_PAGES} 页），留给人工')
    # 用户习惯：录完的 PDF 改名为 `PUR-编号=日期=票号.pdf`。这些票已录，不再识别（即使「再次识别」），
    # 否则每次重跑都为已录票付费（2026-11-22 用户确认：接下来只处理没改名的）
    _marked=re.compile(r'^[^=]*PUR-\d{4}-\d{4,}=\d{3,4}=.+$',re.IGNORECASE)
    _entered=[f for f in manifest['files'] if _marked.match(Path(str(f.get('relative_path') or f.get('source') or '')).stem)]
    if _entered:
        _keep=[f for f in manifest['files'] if f not in _entered]
        manifest=dict(manifest,files=_keep,pdf_count=len(_keep),page_count=sum(int(f.get('pages') or 0) for f in _keep))
        fresh=dict(fresh,files=[f for f in fresh['files'] if not _marked.match(Path(str(f.get('relative_path') or f.get('source') or '')).stem)])
        progress(0,len(_keep),f'跳过已改名（已录）{len(_entered)} 张')
    # 台账按公司名分开（2026-11-22 用户要求）：换公司就换一套已识别记录
    company_name=next((c['name'] for c in store.companies() if c['id']==company),'') if hasattr(store,'companies') else ''
    # 2026-11-22 用户要求：只保留当前路径里待录票的最新一份识别结果，已录 / 不在本路径的数据清掉，避免越用越卡
    try:
        from .cleanup import prune_recognition_data
        pruned=prune_recognition_data(config['output_root'],company,config['invoice_root'],company_name)
        if pruned.get('removed_files'):
            progress(0,len(manifest['files']),f"清理旧识别数据 {pruned['removed_files']} 个文件，保留待录票 {pruned['kept']} 份")
    except Exception:
        pass
    # N4：输出目录里已有识别结果、台账却没登记的票，先补登记，免得被当成新票再花一次钱
    try:
        from .recognition_ledger import existing_results,mark_many
        wanted={f.get('sha256') for f in manifest['files']}
        backfill={sha:no for sha,no in existing_results(config['output_root'],company).items() if sha in wanted}
        added=mark_many(backfill,company=company_name) if backfill else 0
        if added:progress(0,len(manifest['files']),f'识别台账补登记 {added} 张（已有识别结果）')
    except Exception:
        pass
    # 已识别过的文件直接跳过：识别一次就够，重复跑纯烧钱。
    # 用户点「再次识别」时 force=True，全部重跑（2026-11-21 要求）。
    if not force:
        from .recognition_ledger import recognized_shas,result_shas
        # 2026-11-23 实测：台账记着「已识别」、识别结果文件却已不在（推断：早先存在已废弃的 C 盘输出目录），
        # 只看台账就跳过 → 这 5 张既不重识别也没数据，悄悄从待录清单消失。必须结果文件还在才算已识别。
        try:
            have=result_shas(config['output_root'],company)
        except Exception:
            have=None
        done=recognized_shas(company_name)
        if have is not None:
            # 当前路径里「台账说已识别、结果却不在」的票：从台账移除，界面按钮（覆盖率）也跟着对
            stale={f.get('sha256') for f in manifest['files'] if f.get('sha256') in done and f.get('sha256') not in have}
            if stale:
                try:
                    from .recognition_ledger import forget
                    for sha in stale:forget(sha,company_name)
                    progress(0,len(manifest['files']),f'{len(stale)} 张识别结果已不在，重新识别')
                except Exception:
                    pass
            done={sha for sha in done if sha in have}
        kept=[f for f in manifest['files'] if f.get('sha256') not in done]
        if len(kept)!=len(manifest['files']):
            pages=sum(int(f.get('pages') or 0) for f in kept)
            manifest=dict(manifest,files=kept,pdf_count=len(kept),page_count=pages)
            fresh=dict(fresh,files=[f for f in fresh['files'] if f.get('sha256') not in done],
                       pdf_count=len(kept),page_count=pages)
            progress(0,len(kept),f'跳过已识别 {len(done)} 张')
            if not kept:
                return dict(company=str(company),root=manifest['root'],pdf_count=0,page_count=0,
                            model=selected['model'],journal='',files=[],
                            erp_write=False,financial_reviewed=False,
                            simulated=transport is not None,skipped_recognized=True)
    if restrict_sha:
        allowed=set(restrict_sha)
        manifest=dict(manifest,files=[f for f in manifest['files'] if f.get('sha256') in allowed])
        fresh=dict(fresh,files=[f for f in fresh['files'] if f.get('sha256') in allowed])
    identity=lambda m:[(f['relative_path'],f.get('sha256'),f.get('pages')) for f in m['files']]
    if identity(fresh)!=identity(manifest) or not fresh['complete']:raise ValueError('目录在授权后发生变化，请重新开始')
    data=store.path.parent;project=data.parent;output=Path(config['output_root'])
    from .scanner import validate_output
    output=validate_output(output,Path(config['invoice_root']),Path(config['reference_root']) if config.get('reference_root') else None)
    output.mkdir(parents=True,exist_ok=True)
    lock=QLockFile(str(output/('phase2a4-company-'+str(company)+'.lock')));lock.setStaleLockTime(0)
    if not lock.tryLock(0):raise ValueError('当前公司已有批次运行')
    try:
        locals=local_cache(project,company,manifest)
        completed=[0]
        def extraction_progress(event):
            # 带上文件名和状态：界面要显示"正在识别哪张、结果如何"，
            # 只给数字的话用户完全看不出进度（2026-11-20 反馈）。
            completed[0]+=1
            detail=''
            if isinstance(event,dict):
                name=str(event.get('file') or '')
                name=name.rsplit('\\',1)[-1].rsplit('/',1)[-1]
                status=str(event.get('status') or '')
                reason=str(event.get('reason') or '')
                detail=' · '.join(x for x in (name,status,reason) if x)
            progress(completed[0],manifest['pdf_count'],detail)
        journal,state=run(manifest=manifest,company=str(company),output_root=output,reference_root=config.get('reference_root'),template=config['template_path'],
            profile=selected['profile'],provider=selected.get('provider','gemini'),model=selected['model'],capabilities=selected['capabilities'],output_limit=selected['output_limit'],prompt=PROMPT,
            rule_fingerprint='seven-fields-a4-v1',vault=vault or ProjectVault(data),authorized=True,actor=actor,local_results=locals,transport=transport,
            cancelled=cancelled,progress=extraction_progress,
            mapping_confirmed=True,extraction_only=True,fresh=bool(force))
        entries={(r['relative_path'],r.get('sha256')):r for r in state['files'].values()}
        records=[]
        for i,f in enumerate(manifest['files'],1):
            r=entries.get((f['relative_path'],f.get('sha256')),{});record=dict(f,status='needs_attention')
            record.update(result=r.get('result'),usage=r.get('usage'),elapsed_seconds=r.get('elapsed_seconds'),ai_reused=r.get('ai_reused',False))
            if cancelled():record['error']='已暂停；继续时复用完整结果'
            elif r.get('status') in ('extracted','draft_not_importable'):
                saved=json.loads(Path(r['result']).read_text(encoding='utf8'));candidate=saved['candidate'];payload=saved['original_model_output']
                from .fast_policy import english_text
                reasons=[]
                for item in payload['items']:
                    if not english_text(item.get('english_description') or ''):reasons.append('English description contains untranslated text')
                    if item.get('code_status') in ('unknown','unreadable'):reasons.append('Code unreadable or presence uncertain')
                    if item.get('quantity') is None or item.get('unit_price') is None:reasons.append('Quantity or printed unit price missing')
                    if not item.get('original_uom') and not item.get('unit') and (item.get('original_description') or '')[:1].isdigit():reasons.append('Model-number-only product: inspect seller context for a defensible unit inference')
                    if item.get('code_status')=='absent' and 'code & description' in str(item.get('code_evidence','')).lower():reasons.append('Reinspect combined Product Code & Description: is there a clear delimiter, or only descriptive model text?')
                if payload.get('table_complete') is False:reasons.append('Incomplete table')
                if reasons and not cancelled():
                    prompt=PROMPT+'\nTARGETED SECOND READ (one attempt only): '+ '; '.join(sorted(set(reasons)))+'\nEnglish description MUST contain English words only, with full technical model numbers preserved. Translate Arabic words rather than copying Arabic into english_description. Inspect the PDF again. Do not infer a transaction unit from dimensions alone. A model-number-only bearing with supporting supplier context may reasonably be counted in PCS, but label inferred, never printed. Do not invent a code from a description prefix. Return ALL item rows and keep every printed price and quantity faithful.'
                    single=dict(manifest,files=[f],pdf_count=1,page_count=f['pages'])
                    second_journal,second=run(manifest=single,company=str(company),output_root=output,reference_root=config.get('reference_root'),template=config['template_path'],
                        profile=selected['profile'],provider=selected.get('provider','gemini'),model=selected['model'],capabilities=selected['capabilities'],output_limit=selected['output_limit'],prompt=prompt,
                        rule_fingerprint='seven-fields-a4-recheck-v1',vault=vault or ProjectVault(data),authorized=True,actor=actor,local_results=locals,transport=transport,
                        cancelled=cancelled,mapping_confirmed=True,extraction_only=True,fresh=bool(force))
                    second_record=next((x for x in second['files'].values() if x.get('sha256')==f['sha256']),{})
                    record.update(initial_result=r['result'],recheck_journal=str(second_journal),recheck_status=second_record.get('status'),recheck_usage=second_record.get('usage'),recheck_reused=second_record.get('ai_reused',False))
                    if second_record.get('status') in ('extracted','draft_not_importable'):
                        revised=json.loads(Path(second_record['result']).read_text(encoding='utf8'))
                        if len(revised['candidate']['items'])<len(candidate['items']):record['recheck_warning']='复查返回更少商品行，保留完整初次候选'
                        else:
                            from .fast_refinement import refine
                            from .fast_live import normalize
                            payload,changes=refine(payload,revised['original_model_output'])
                            candidate=normalize(payload,str(company),f['sha256'],selected['model'],candidate['selected_pages'],transport is not None)
                            projection=dict(payload_for_export=payload,candidate=candidate,source_results=[r['result'],second_record['result']],operations=changes,financial_reviewed=False)
                            projection_hash=sha256(json.dumps(projection,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
                            projection_path=Path(r['result']).parent/(projection_hash+'.export-projection.json')
                            if not projection_path.exists():atomic_json(projection_path,projection)
                            record.update(export_projection=str(projection_path),recheck_result=second_record['result'],refinements=changes)

                    else:record['recheck_warning']='定向复查未完成；保留初次候选，不再自动重试'
                elif not cancelled():
                    # 复验（用户 2026-11-21 要求）：没有明显质量问题时也独立再读一次，
                    # 只比关键字段，用来区分「票面有问题」和「这一次识别有问题」。
                    # 不发现问题就不 refine 合并，避免无谓改动结果。
                    verify_prompt=PROMPT+'\nVERIFICATION PASS: read the same PDF again from scratch and return the same schema. Do not hunt for problems; simply transcribe exactly what is printed. Keep every printed price, quantity, VAT and invoice number faithful, and return every item row.'
                    single=dict(manifest,files=[f],pdf_count=1,page_count=f['pages'])
                    v_journal,v_state=run(manifest=single,company=str(company),output_root=output,reference_root=config.get('reference_root'),template=config['template_path'],
                        profile=selected['profile'],provider=selected.get('provider','gemini'),model=selected['model'],capabilities=selected['capabilities'],output_limit=selected['output_limit'],prompt=verify_prompt,
                        rule_fingerprint='verify-pass-v1',vault=vault or ProjectVault(data),authorized=True,actor=actor,local_results=locals,transport=transport,
                        cancelled=cancelled,mapping_confirmed=True,extraction_only=True,fresh=bool(force))
                    v_record=next((x for x in v_state['files'].values() if x.get('sha256')==f['sha256']),{})
                    record.update(verify_journal=str(v_journal),verify_status=v_record.get('status'),verify_usage=v_record.get('usage'))
                    if v_record.get('status') in ('extracted','draft_not_importable'):
                        v_saved=json.loads(Path(v_record['result']).read_text(encoding='utf8'))
                        cmp=_verify_compare(_key_snapshot(payload),_key_snapshot(v_saved['original_model_output']))
                        record['verify']=cmp
                        issue=_ticket_issue(_key_snapshot(payload),config.get('company_vat') or '')
                        if issue:
                            # 票面硬伤：两次独立读取都这样，说明不是识别问题，交给人工
                            record['ticket_issue']=issue
                            record['status']='needs_attention'
                            record['error']='票面问题：'+issue
                        suspect=_read_suspect(payload)
                        if (not cmp['agree'] or suspect) and not cancelled():
                            # R-84（用户 2026-11-25：发票模糊看不清时允许裁剪放大）：两次读取不一致、或读出的 VAT 位数不对 /
                            # 金额不闭合（模糊票常见，两次都可能看错），第三轮把首末页上下两半放大锐化再读一次。
                            # 放大读与初次一致且没有读取硬伤 → 通过；与复验一致或修好了硬伤 → 改用放大读；否则交人工
                            doubt='; '.join(list(cmp['diff'])+suspect)[:400]
                            z_prompt=PROMPT+'\nENLARGED CROPS READ (one attempt only): this invoice may be blurry; earlier reads look doubtful about: '+doubt+'. Enlarged, sharpened crops of the first and last pages follow the full pages. Read every printed digit from the crops; transcribe exactly, never guess. Return the same schema with every item row.'
                            z_journal,z_state=run(manifest=single,company=str(company),output_root=output,reference_root=config.get('reference_root'),template=config['template_path'],
                                profile=selected['profile'],provider=selected.get('provider','gemini'),model=selected['model'],capabilities=selected['capabilities'],output_limit=selected['output_limit'],prompt=z_prompt,
                                rule_fingerprint='verify-zoom-v1',vault=vault or ProjectVault(data),authorized=True,actor=actor,local_results=locals,transport=transport,
                                cancelled=cancelled,mapping_confirmed=True,extraction_only=True,fresh=bool(force))
                            z_record=next((x for x in z_state['files'].values() if x.get('sha256')==f['sha256']),{})
                            record.update(zoom_journal=str(z_journal),zoom_status=z_record.get('status'))
                            if z_record.get('status') in ('extracted','draft_not_importable'):
                                z_saved=json.loads(Path(z_record['result']).read_text(encoding='utf8'))
                                z_out=z_saved['original_model_output']
                                with_first=_verify_compare(_key_snapshot(payload),_key_snapshot(z_out))
                                with_verify=_verify_compare(_key_snapshot(v_saved['original_model_output']),_key_snapshot(z_out))
                                z_suspect=_read_suspect(z_out)
                                fixed=bool(suspect) and not z_suspect
                                if with_first['agree'] and not suspect:
                                    cmp=dict(cmp,agree=True,diff=[],zoom='放大复读与初次识别一致')
                                    record['verify']=cmp
                                elif (with_verify['agree'] or fixed) and not z_suspect and len(z_out.get('items') or [])>=len(payload.get('items') or []):
                                    from .fast_live import normalize
                                    payload=z_out
                                    candidate=normalize(payload,str(company),f['sha256'],selected['model'],candidate['selected_pages'],transport is not None)
                                    projection=dict(payload_for_export=payload,candidate=candidate,source_results=[r['result'],z_record['result']],
                                                    operations=[dict(source='enlarged_crops_read',diff=cmp['diff'])],financial_reviewed=False)
                                    projection_hash=sha256(json.dumps(projection,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
                                    projection_path=Path(r['result']).parent/(projection_hash+'.export-projection.json')
                                    if not projection_path.exists():atomic_json(projection_path,projection)
                                    record.update(export_projection=str(projection_path),zoom_result=z_record['result'])
                                    cmp=dict(cmp,agree=True,diff=[],zoom=('放大复读修好了读取硬伤（'+'；'.join(suspect)[:80]+'），改用放大复读结果') if fixed
                                             else '放大复读与复验一致，改用放大复读结果')
                                    record['verify']=cmp
                                else:
                                    cmp=dict(cmp,zoom='放大复读与前两次都不一致')
                                    record['verify']=cmp
                        if not cmp['agree']:
                            # 两次独立读取结果不一致（放大复读也没能定）：交人工
                            record['status']='needs_attention'
                            record['error']='复验不一致：'+'; '.join(cmp['diff'])
                            record['verify_result']=v_record['result']
                        else:
                            record['verify_result']=v_record['result']
                    else:
                        record['verify_warning']='复验未完成；保留初次结果'
                    # N23（2026-11-22）：复验结论原来只写进 latest.json（每批覆盖、跳过已识别的票时还是空的），
                    # 生成录入数据根本读不到，复验不一致 / 票面硬伤的票照样被自动录入。存一份旁注跟着识别结果走。
                    try:
                        review_path=Path(r['result']).with_name(Path(r['result']).name.replace('.extraction.json','.review.json'))
                        atomic_json(review_path,dict(agree=(record.get('verify') or {}).get('agree'),
                            diff=(record.get('verify') or {}).get('diff') or [],ticket_issue=record.get('ticket_issue') or '',
                            verify_warning=record.get('verify_warning') or '',
                            # R-84：放大复读结果被采用时，生成录入数据改用它（entrydata 读 use_result）
                            use_result=record.get('zoom_result') or '',zoom=(record.get('verify') or {}).get('zoom') or ''))
                    except Exception:
                        pass
                # R-57（用户 2026-11-23）：票号必须与票面一致，绝不允许录错。识别票号与文件名不一致时
                # 立刻重读票面上的票号，判断是识别错还是文件名错（2079363RI 被读成 2079363R，复验两次都一样，
                # 文件名核对又因「包含即一致」漏掉，错号进了 ERP）。结论写进 .review.json 跟着识别结果走。
                if not cancelled():
                    try:
                        from .erp.entrydata import filename_invoice_token
                        recognized_no=str((payload.get('invoice_info') or {}).get('supplier_invoice_no') or '').strip()
                        name_status,name_token=filename_invoice_token(recognized_no,f.get('source') or f.get('relative_path'))
                        if name_status in ('conflict','format'):   # format：字母数字一样、写法不同，也重读票面（用户：按照票面）
                            single=dict(manifest,files=[f],pdf_count=1,page_count=f['pages'])
                            c_journal,c_state=run(manifest=single,company=str(company),output_root=output,reference_root=config.get('reference_root'),template=config['template_path'],
                                profile=selected['profile'],provider=selected.get('provider','gemini'),model=selected['model'],capabilities=selected['capabilities'],output_limit=selected['output_limit'],
                                prompt=PROMPT+INVOICE_NO_CHECK_PROMPT.format(recognized=recognized_no,filename=name_token),
                                rule_fingerprint='invoice-no-check-v1',vault=vault or ProjectVault(data),authorized=True,actor=actor,local_results=locals,transport=transport,
                                cancelled=cancelled,mapping_confirmed=True,extraction_only=True,fresh=bool(force))
                            c_record=next((x for x in c_state['files'].values() if x.get('sha256')==f['sha256']),{})
                            face=''
                            if c_record.get('status') in ('extracted','draft_not_importable'):
                                c_saved=json.loads(Path(c_record['result']).read_text(encoding='utf8'))
                                face=str(((c_saved.get('original_model_output') or {}).get('invoice_info') or {}).get('supplier_invoice_no') or '').strip()
                            verdict=_invoice_no_verdict(recognized_no,name_token,face)
                            check=dict(recognized=recognized_no,filename=name_token,face=face,verdict=verdict,journal=str(c_journal))
                            record['invoice_no_check']=check
                            if verdict!='filename_ok':
                                record['status']='needs_attention'
                                record['error']=('文件名票号写错（票面 '+face+'，文件名 '+name_token+'）' if verdict=='filename_wrong'
                                                 else '票号复核不一致（识别 '+recognized_no+'，文件名 '+name_token+'，重读 '+(face or '读不到')+'）')
                            review_path=Path(r['result']).with_name(Path(r['result']).name.replace('.extraction.json','.review.json'))
                            try:review=json.loads(review_path.read_text(encoding='utf8'))
                            except (OSError,ValueError):review={}
                            review['invoice_no_check']=check
                            atomic_json(review_path,review)
                    except Exception as exc:
                        record['invoice_no_check_warning']='票号复核未完成：'+type(exc).__name__
                local=locals.get((f['relative_path'],f['sha256']))
                if local is None and transport is None:
                    try:
                        from .fast_ocr import check
                        local=check(f['source'],company,output,cancelled)
                    except InterruptedError:record['error']='已暂停'
                    except Exception as exc:record['ocr_warning']='本地复查未完成：'+type(exc).__name__
                # Only an explicitly selected group may allocate. Otherwise exact
                # existing classification suggestions can be used where no manual
                # row plan exists; no company configuration is modified.
                group=stock_group
                suggestion=payload.get('stock_group_suggestion')
                if not group and suggestion in {g['name'] for g in store.stock_rules(company)}:
                    ui=data/'ui-state.sqlite3';manual=False
                    if ui.exists():
                        with sqlite3.connect(ui.resolve().as_uri()+'?mode=ro',uri=True) as db:
                            plans=db.execute('SELECT value FROM ui_preferences WHERE company=? AND key LIKE ?',(str(company),'review-item-plan:'+f['sha256']+':%')).fetchall()
                            manual=any(json.loads(p[0]).get('groups') for p in plans)
                    if not manual:group=suggestion
                    else:record['group_warning']='已有人工分组计划；快速流程不重新分配分组'

                common=dict(company=company,invoice_root=config['invoice_root'],output_root=output,reference_root=config.get('reference_root'),template=config['template_path'],source=f['source'],candidate=candidate,local=local,mapping_confirmed=True,allow_synthetic=transport is not None)
                try:
                    result=export_printed(**common,payload=payload,fast=True,store=store,stock_group=group)
                    record.update(status='generated_with_warnings' if result['warnings'] else 'generated',excel=result)
                except (ValueError,OSError) as exc:
                    record['error']=str(exc)
                    try:record['draft']=write_draft(**common,prompt_version='seven-fields-a4')
                    except (ValueError,OSError) as draft_error:
                        record.update(status='failed',draft_error=str(draft_error))
            else:record.update(status='failed' if r.get('status')=='failed' else 'needs_attention',error=r.get('error','尚未识别'))
            records.append(record);progress(i,manifest['pdf_count'])
            # 识别成功就记台账：下次扫描到同一份文件直接跳过。
            if record.get('status') in ('generated','generated_with_warnings'):
                try:
                    from .recognition_ledger import mark
                    mark(f.get('sha256') or '', status=str(record['status']),company=company_name)
                except Exception as exc:
                    record['ledger_warning']=f'{type(exc).__name__}: {exc}'
        index=dict(company=str(company),root=manifest['root'],pdf_count=manifest['pdf_count'],page_count=manifest['page_count'],model=selected['model'],journal=str(journal),files=records,erp_write=False,financial_reviewed=False,simulated=transport is not None)
        base=output/('company-'+sha256(str(company).encode()).hexdigest()[:16])/'fast-seven'
        atomic_json(base/'latest.json',index)
        return index
    finally:lock.unlock()

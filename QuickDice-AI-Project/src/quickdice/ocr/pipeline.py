"""Resumable local recognition. Page checkpoints survive worker cancellation."""
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import time
import pymupdf as fitz
import numpy as np
from .document import MAX_PAGES, analyze_page, render, quality, enhance, deskew, restore_boxes
from .extraction import extract_invoice
from .providers import create_provider, DEFAULT_MODELS
from .repository import ReviewRepository
from .schema import PageKind, PageResult, Token
from ..scanner import scan_invoices, validate_output, mirrored_path


def atomic_json(path,value):
    # E 盘（exFAT）上 Path.replace 覆盖已存在文件会 FileExistsError，
    # 重识别同一张票直接失败（2026-11-21 实测）。统一走封装好的写入。
    from ..paths import atomic_write_text
    atomic_write_text(path,json.dumps(value,ensure_ascii=False,indent=2))


def hydrate_page(value):
    value=dict(value)
    for key in ('tokens','embedded'):
        value[key]=[Token(**token) for token in value.get(key,[])]
    return PageResult(**value)


class RecognitionPipeline:
    def __init__(self,root,output,company,provider='tesseract',fallback=None,models=DEFAULT_MODELS,
                 dpi=300,preprocess=True,filename_rule=None,progress=None,cancelled=None):
        if not str(company) or len(str(company))>100: raise ValueError('需要有效公司标识')
        if not 150<=dpi<=400: raise ValueError('DPI 必须为150–400')
        self.root=Path(root).resolve(strict=True)
        self.output=validate_output(Path(output),self.root)
        self.company=str(company)
        # Directory name cannot escape output even with editable company names.
        self.base=self.output/('company-'+hashlib.sha256(self.company.encode()).hexdigest()[:16])/'recognition'
        self.base.mkdir(parents=True,exist_ok=True)
        self.repository=ReviewRepository(self.base/'review.sqlite3')
        self.primary=create_provider(provider,models)
        self.fallback_name=fallback
        self.fallback=create_provider(fallback,models) if fallback else None
        self.models=models
        self.dpi=dpi
        self.preprocess=preprocess
        self.filename_rule=filename_rule
        self.progress=progress or (lambda event:None)
        self.cancelled=cancelled or (lambda:False)

    def check_cancel(self):
        if self.cancelled(): raise InterruptedError('已取消，完整页面缓存已保留')

    def recognize(self,pdf):
        pdf=Path(pdf).resolve(strict=True)
        relative=pdf.relative_to(self.root)
        digest=hashlib.sha256(pdf.read_bytes()).hexdigest()
        dest=mirrored_path(self.base,relative,'.analysis')/digest[:16]
        dest.mkdir(parents=True,exist_ok=True)
        self.repository.job(self.company,digest,pdf,'running')
        signature=hashlib.sha256(json.dumps([self.primary.fingerprint,self.fallback.fingerprint if self.fallback else None,self.dpi,self.preprocess,'2A.4']).encode()).hexdigest()[:20]
        pages=[]
        try:
            with fitz.open(pdf) as document:
                if document.needs_pass: raise ValueError('PDF 已加密，需要先提供可读取的工作副本')
                if not 0<len(document)<=MAX_PAGES: raise ValueError('PDF 页数超出1–100页限制')
                for page in document:
                    self.check_cancel()
                    number=page.number+1
                    cache=dest/f'page-{number}-{signature}.json'
                    if cache.exists():
                        result=hydrate_page(json.loads(cache.read_text('utf-8')))
                        if Path(result.image).is_file():
                            result.cached=True
                            pages.append(result)
                            self.progress(dict(event='page',pdf=str(pdf),page=number,total=len(document),cached=True))
                            continue
                    self.progress(dict(event='page_start',pdf=str(pdf),page=number,total=len(document),cached=False))
                    start=time.perf_counter()
                    kind,embedded,info=analyze_page(page)
                    original=render(page,self.dpi)
                    image_path=dest/f'page-{number}-{self.dpi}dpi.png'
                    image_temp=image_path.with_suffix('.partial.png')
                    original.save(image_temp)
                    image_temp.replace(image_path)
                    info.update(quality(original))
                    result=PageResult(number,str(kind),original.width,original.height,str(image_path),embedded=embedded,quality=info)
                    if kind!=PageKind.TEXT:
                        working=original
                        matrix=np.eye(3)
                        if self.preprocess:
                            # OSD only when provider exposes it. Confident quarter-turns only.
                            if hasattr(self.primary,'orientation'):
                                try:
                                    orientation=self.primary.orientation(original)
                                    degrees=int(orientation.get('orient_deg',0)) if orientation else 0
                                    if orientation and orientation.get('orient_conf',0)>=10 and degrees in (90,180,270):
                                        w,h=original.size
                                        matrices={90:[[0,1,0],[-1,0,w],[0,0,1]],180:[[-1,0,w],[0,-1,h],[0,0,1]],270:[[0,-1,h],[1,0,0],[0,0,1]]}
                                        working=original.rotate(degrees,expand=True)
                                        matrix=np.array(matrices[degrees],dtype=float)
                                        info['orientation_correction_ccw']=degrees
                                except RuntimeError as exc:
                                    info['orientation_warning']=str(exc)
                            working,skew,angle=deskew(working)
                            matrix=skew@matrix
                            info['deskew_degrees']=angle
                        self.check_cancel()
                        tokens=self.primary.recognize(working,number)
                        result.tokens=restore_boxes(tokens,matrix,original.size,working.size)
                        result.attempts.append(dict(provider=self.primary.name,variant='original/conditional geometry',tokens=len(tokens)))
                        confidences=[t.confidence for t in tokens if t.confidence is not None]
                        weak=len(tokens)<12 or (confidences and sum(confidences)/len(confidences)<.65)
                        if weak and self.preprocess:
                            self.check_cancel()
                            retry=self.primary.recognize(enhance(working),number)
                            result.attempts.append(dict(provider=self.primary.name,variant='contrast/light-denoise',tokens=len(retry)))
                            # Keep both attempts separate; never silently merge numeric alternatives.
                            atomic_json(dest/f'page-{number}-retry.json',[asdict(t) for t in restore_boxes(retry,matrix,original.size,working.size)])
                            info['alternate_ocr_available']=True
                        if weak and self.fallback_name:
                            self.check_cancel()
                            if self.fallback is None: self.fallback=create_provider(self.fallback_name,self.models)
                            alternate=self.fallback.recognize(original,number)
                            result.attempts.append(dict(provider=self.fallback.name,variant='fallback (evidence only)',tokens=len(alternate)))
                            atomic_json(dest/f'page-{number}-fallback.json',[asdict(t) for t in alternate])
                            info['alternate_ocr_available']=True
                        if weak: result.kind=str(PageKind.LOW_QUALITY)
                    result.elapsed=time.perf_counter()-start
                    atomic_json(cache,asdict(result))
                    pages.append(result)
                    self.progress(dict(event='page',pdf=str(pdf),page=number,total=len(document),cached=False))
            self.check_cancel()
            if hashlib.sha256(pdf.read_bytes()).hexdigest()!=digest: raise RuntimeError('源文件在识别期间改变，已停止输出')
            invoice=extract_invoice(pdf,digest,self.company,pages,self.filename_rule)
            self.quality_rechecks(invoice,dest)
            # Preserve the Phase 2A invoice.json and raw page checkpoints.
            result_path=dest/'invoice-faithful.json'
            from .result_history import preserve_result
            atomic_json(result_path,preserve_result(result_path,invoice.to_dict()))
            self.repository.job(self.company,digest,pdf,'needs_review',result_path)
            self.progress(dict(event='result',path=str(result_path),repository=str(self.repository.path)))
            return result_path
        except BaseException as exc:
            self.repository.job(self.company,digest,pdf,'interrupted' if isinstance(exc,InterruptedError) else 'failed')
            raise

    def quality_rechecks(self,invoice,dest):
        """At most two targeted local retries. Keep raw values; attach OCR alternatives."""
        import re
        from .extraction import decimal_value
        def candidate(field,value,evidence,source):
            if value not in field.candidates:field.candidates.append(value)
            field.candidate_records.append(dict(value=value,source=source,evidence=[asdict(t) for t in evidence],confirmed=False))
            if field.value is not None and field.value!=value:field.status='candidate_conflict'
            field.issues.append('重识别仅补充未确认候选；未覆盖原结构化值或人工修正')
        # An Arabic-only summary can have good English numerical OCR but unreadable
        # labels. Reread ONLY the detected summary region; use Arabic labels with
        # the original provider's numbers, preserving both sources and conflicts.
        if invoice.fields['invoice_total'].value is None and invoice.tables:
            table=invoice.tables[-1];page=table['page'];bottom=table['bbox'][3]
            box=table.get('summary_bbox') or [table['bbox'][0],max(0,bottom-.008),table['bbox'][2],min(.94,bottom+.20)]
            try:
                self.check_cancel()
                provider=create_provider('rapid-arabic',self.models)
                signature=hashlib.sha256(json.dumps([invoice.sha256,provider.fingerprint,page,box,self.dpi,'summary-v2']).encode()).hexdigest()[:16]
                path=dest/'quality-rechecks'/('bilingual-summary-'+signature+'.json')
                if path.exists():record=json.loads(path.read_text('utf-8'))
                else:
                    original=self.primary
                    try:
                        self.primary=provider
                        tokens=self.region(Path(invoice.source_pdf),page,box)
                    finally:self.primary=original
                    record=dict(source='local_arabic_summary_ocr',provider=provider.name,page=page,box=box,tokens=[asdict(t) for t in tokens])
                    atomic_json(path,record)
                from .extraction import proposals,normalize
                raw=[t for p in invoice.pages if p.number==page for t in (p.tokens or p.embedded)]
                primary=[]
                for t in raw:
                    text=t.text.strip()
                    match=re.fullmatch(r'\.(\d[\d,]*\.\d{2})',text)
                    primary.append(Token(match[1],t.box,t.confidence,t.provider,t.page,t.text,'extra_leading_dot_cleanup') if match else t)
                labels=[Token(**t) for t in record['tokens'] if len(re.findall(r'[\u0600-\u06ff]',t['text']))>=3 and not re.search(r'\d',normalize(t['text']))]
                for key in ('invoice_total','amount_before_tax','vat_amount'):
                    field=invoice.fields[key]
                    field.rechecks.append(record)
                    candidates=proposals(key,primary+labels)
                    values=list(dict.fromkeys(v for v,_ in candidates))
                    for value,evidence in candidates:
                        candidate(field,value,evidence,'ocr_retry')
                if any(re.search(r'ريال\s*سعودي',t['text']) for t in record['tokens']):
                    currency_evidence=[Token(**t) for t in record['tokens'] if re.search(r'ريال\s*سعودي',t['text'])]
                    candidate(invoice.fields['currency'],'SAR',currency_evidence,'ocr_retry_literal_currency')
            except InterruptedError:raise
            except Exception as exc:
                invoice.fields['invoice_total'].issues.append('本地阿拉伯语汇总重识别不可用：'+str(exc))
            from .finance import validate
            validate(invoice)
        requested=[]
        for check in invoice.checks:
            if check['status']!='suspicious':continue
            key=check['code'].removeprefix('precision.') if check['code'].startswith('precision.') else 'balance_due' if check['code']=='invoice.balance' else None
            if key in invoice.fields and key not in requested:requested.append(key)
        for key in requested[:2]:
            self.check_cancel()
            field=invoice.fields[key]
            tokens=field.evidence
            if not tokens:continue
            numeric=[t for t in tokens if decimal_value(t.text.strip(' #():'))==field.value]
            tokens=numeric or tokens
            page=tokens[0].page
            tokens=[t for t in tokens if t.page==page]
            box=[max(0,min(t.box[0] for t in tokens)-.012),max(0,min(t.box[1] for t in tokens)-.008),
                 min(1,max(t.box[2] for t in tokens)+.012),min(1,max(t.box[3] for t in tokens)+.008)]
            identity=hashlib.sha256(json.dumps([invoice.sha256,self.primary.fingerprint,page,box,'quality-region-v1']).encode()).hexdigest()[:16]
            path=dest/'quality-rechecks'/(key+'-'+identity+'.json')
            self.progress(dict(event='quality_retry',field=key,page=page,pdf=invoice.source_pdf))
            if path.exists():result=json.loads(path.read_text('utf-8'))
            else:
                try:
                    result=dict(field=key,page=page,box=box,provider=self.primary.name,source='local_region_ocr',tokens=[asdict(t) for t in self.region(Path(invoice.source_pdf),page,box)])
                except Exception as exc:result=dict(field=key,page=page,box=box,error=str(exc))
                atomic_json(path,result)
            field.rechecks.append(result)
            for token in result.get('tokens',[]):
                for raw in re.findall(r'(?<![\w.])-?\d[\d,]*(?:\.\d+)?(?![\w.])',token['text']):
                    value=decimal_value(raw)
                    if value is not None:candidate(field,value,[Token(**token)],'local_region_ocr')
            field.issues.append('已自动局部 OCR；补充候选待核实，原始值未被算术推算或重识别静默覆盖')

    def batch(self):
        results=[]
        self.batch_errors=[]
        for item in scan_invoices(self.root):
            self.check_cancel()
            try:
                results.append(self.recognize(item.source))
            except InterruptedError: raise
            except Exception as exc:
                self.batch_errors.append(dict(pdf=str(item.source),message=str(exc)))
                self.progress(dict(event='error',pdf=str(item.source),message=str(exc)))
        return results

    def region(self,pdf,page_number,box):
        """One explicitly requested region retry, source coordinates remain normalized."""
        import pymupdf as fitz
        pdf=Path(pdf).resolve(strict=True)
        pdf.relative_to(self.root)
        if len(box)!=4 or not 0<=box[0]<box[2]<=1 or not 0<=box[1]<box[3]<=1: raise ValueError('区域无效')
        with fitz.open(pdf) as doc:
            image=render(doc[page_number-1],self.dpi)
        w,h=image.size
        pixels=(int(box[0]*w),int(box[1]*h),int(box[2]*w),int(box[3]*h))
        if pixels[2]-pixels[0]<8 or pixels[3]-pixels[1]<8: raise ValueError('区域过小')
        cropped=image.crop(pixels)
        tokens=self.primary.recognize(enhance(cropped),page_number)
        for token in tokens:
            x0,y0,x1,y1=token.box
            token.box=[(pixels[0]+x0*cropped.width)/w,(pixels[1]+y0*cropped.height)/h,
                       (pixels[0]+x1*cropped.width)/w,(pixels[1]+y1*cropped.height)/h]
        return tokens


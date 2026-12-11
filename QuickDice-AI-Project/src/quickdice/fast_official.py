"""Atomic A-Q export. Legacy reviewed policy and explicit AI-first policy.

The AI-first policy permits absent Code / unknown Unit, with provenance. Only
that opt-in path can use the independent, versioned production code ledger.
"""
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
import json,os,tempfile
import pymupdf
from openpyxl import Workbook,load_workbook
from .excel import ALLOWED_COLUMNS,COLUMN_COUNT,inspect_template
from .fast_draft import _expected
from .fast_recheck import compare
from .scanner import validate_output

def _check(path,headers,rows,formats,identity):
    book=load_workbook(path,read_only=True,data_only=False)
    try:
        s=book.active
        if s.title!='QuickDice' or s.max_column!=COLUMN_COUNT or s.max_row!=len(rows)+1 or book.properties.keywords!=identity:raise ValueError('输出身份或尺寸不匹配')
        if [c.value for c in next(s.iter_rows(max_row=1))]!=headers:raise ValueError('标题不匹配')
        for ix,(actual,expected) in enumerate(zip(s.iter_rows(min_row=2),rows)):
            for col,(cell,value) in enumerate(zip(actual,expected),1):
                if cell.data_type=='f' or (col not in ALLOWED_COLUMNS and cell.value is not None):raise ValueError('公式或禁填列')
                if col in (5,17) and value is not None:
                    if Decimal(str(cell.value))!=Decimal(str(value)):raise ValueError('数字不一致')
                elif cell.value!=value:raise ValueError('单元格不一致')
            for col,fmt in ((5,formats[ix][0]),(17,formats[ix][1])):
                if fmt and actual[col-1].number_format!=fmt:raise ValueError('精度不一致')
    finally:book.close()

def export_printed(*,company,invoice_root,output_root,reference_root,template,source,candidate,payload,local,mapping_confirmed,allow_synthetic=False,fast=False,store=None,stock_group=None):
    if not mapping_confirmed:raise ValueError('D/J 规则未确认')
    root=Path(invoice_root).resolve(strict=True);source=Path(source).resolve(strict=True)
    if not source.is_relative_to(root):raise ValueError('PDF 不属于公司目录')
    digest=sha256(source.read_bytes()).hexdigest()
    if str(candidate.get('company_id'))!=str(company) or candidate.get('sha256')!=digest or (candidate.get('simulated') and not allow_synthetic):raise ValueError('公司或 PDF 身份不一致')
    with pymupdf.open(source) as pdf:pages=len(pdf)
    if sorted(candidate.get('selected_pages',[]))!=list(range(1,pages+1)):raise ValueError('缺少页面')
    if fast:
        from .fast_policy import prepare
        candidate,warnings,details=prepare(payload,candidate)
        if local is not None:
            if str(local.get('company_id'))!=str(company) or local.get('sha256')!=digest:raise ValueError('OCR 公司或原件身份不符')
            check=compare(payload,local,candidate)
            if check['unassociated_ai_rows']:warnings.append('部分 OCR 行未关联；保留完整 AI 商品表')
            warnings.extend(f"第 {r.get('ai_row','?')} 行 {r['field']} OCR 候选不同，未改写 AI 候选" for r in check['line_comparison'] if r['status']=='conflict')
        else:warnings.append('本地 OCR 缓存不可用')
        rows,formats=_expected(candidate,[],True)
        if any(r[i] is None for r in rows for i in (2,4,16)):raise ValueError('关键商品数据无法输出')
        inspect_template(Path(template))
        validate_output(Path(output_root),root,Path(reference_root) if reference_root else None)
        if store:
            from .export_codes import reserve
            assigned=reserve(store,company,digest,candidate,details,stock_group)
            for detail in details:
                if detail['row'] in assigned:
                    code=assigned[detail['row']];detail.update(code=code,code_source='generated',stock_group=stock_group)
                    candidate['items'][detail['row']-1]['item_code'].update(value=code,source='generated')
        rows,formats=_expected(candidate,[],True)
    else:
        check=compare(payload,local,candidate);items=payload.get('items',[])
        if not items or check['unassociated_ai_rows'] or check['candidate_links']!=len(items) or check['ocr_rows']!=len(items):raise ValueError('商品行无法可靠关联')
        if len(candidate.get('items',[]))!=len(items):raise ValueError('候选与模型响应行数不一致')
        for row,normalized in zip(items,candidate['items']):
            # First release is restricted to unchanged original English descriptions;
            # multilingual translation must have separately verified preservation.
            desc=row.get('original_description');eng=row.get('english_description')
            if not row.get('code'):raise ValueError('票面 Code 未确定，不能生成替代编码')
            if not desc or not desc.isascii() or desc!=eng:raise ValueError('原文与英文描述未能安全确认')
            for source_key,target_key in (('code','item_code'),('english_description','description'),('quantity','quantity'),('unit_price','unit_price'),('original_uom','uom')):
                if row.get(source_key)!=(normalized.get(target_key) or {}).get('value'):raise ValueError('模型响应与导出候选不一致')
        for c in check['line_comparison']:
            if c['field'] in ('item_code','description','quantity','unit_price') and c['status'] not in ('equal','format_equal'):raise ValueError('关键商品候选缺失或冲突')
        warnings=[f"{r['field']} 的 AI 与 OCR 候选不一致，未自动改写" for r in check['header'] if r['status']=='conflict']
        rows,formats=_expected(candidate,warnings,True)
        if any(r[i] is None for r in rows for i in (1,2,4,16)):raise ValueError('导出必要字段缺失')
    headers=inspect_template(Path(template))['headers']
    identity=sha256(json.dumps(['fast-seven-a4-v1' if fast else 'official-printed-a-q-v2',str(company),digest,candidate,headers],sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
    out=validate_output(Path(output_root),root,Path(reference_root) if reference_root else None)
    base=(out/('company-'+sha256(str(company).encode()).hexdigest()[:16])/'QUICKDICE-EXPORT'/source.relative_to(root).parent).resolve()
    if not base.is_relative_to(out.resolve()):raise ValueError('输出越界')
    base.mkdir(parents=True,exist_ok=True);target=base/(source.name+'.'+identity[:16]+'.xlsx')
    if target.exists():_check(target,headers,rows,formats,identity);reused=True
    else:
        book=Workbook();s=book.active;s.title='QuickDice';book.properties.keywords=identity
        book.properties.title='QuickDice export - financial review pending';s.append(headers)
        for row in rows:s.append(row)
        for cells in s.iter_rows():
            for c in cells:
                if isinstance(c.value,str):c.data_type='s'
        for i,(price,qty) in enumerate(formats,2):
            if price:s.cell(i,5).number_format=price
            if qty:s.cell(i,17).number_format=qty
        fd,tmpname=tempfile.mkstemp(prefix='.export-',suffix='.xlsx',dir=base);os.close(fd);tmp=Path(tmpname)
        try:
            book.save(tmp);book.close();_check(tmp,headers,rows,formats,identity)
            if os.name=='nt':os.rename(tmp,target)
            else:os.link(tmp,target)
        finally:book.close();tmp.unlink(missing_ok=True)
        _check(target,headers,rows,formats,identity);reused=False
    return dict(source=str(source),source_sha256=digest,output=str(target),output_sha256=sha256(target.read_bytes()).hexdigest(),rows=len(rows),identity=identity,reused=reused,code_allocations=sum(d['code_source']=='generated' for d in details) if fast else 0,warnings=warnings,financial_reviewed=False,details=details if fast else [])

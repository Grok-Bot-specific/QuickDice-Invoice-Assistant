"""Explicitly non-importable diagnostic XLSX from an existing AI candidate.

This is not the AI-first production pipeline. No numbering is allocated and
missing fields are never guessed. All records remain unconfirmed candidates.
"""
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
import json,os,tempfile
import pymupdf
from openpyxl import Workbook,load_workbook
from .excel import ALLOWED_COLUMNS,COLUMN_COUNT,inspect_template,exact_number
from .review_export import decimal_value
from .scanner import validate_output

VERSION='historical-ai-diagnostic-v1'

def _field(row,key):return (row.get(key) or {}).get('value')

def _number(value,label,warnings):
    if value is None or not str(value).strip():warnings.append(f'{label} 缺失');return None,None
    try:
        decimal=decimal_value(value);value,fmt=exact_number(decimal)
        return value,fmt
    except (ValueError,ArithmeticError,OverflowError):warnings.append(f'{label} 不可安全表示');return None,None

def _expected(candidate,warnings,mapping_confirmed=False):
    rows=[];formats=[]
    for i,item in enumerate(candidate['items'],1):
        code=_field(item,'item_code');description=_field(item,'description')
        original_unit=_field(item,'uom')
        unit=original_unit if original_unit and str(original_unit).isascii() else None
        if not unit:warnings.append(f'第 {i} 行票面英文 Unit 未确定')
        for key,value in (('item_code',code),('description',description),('unit',unit)):
            cell=item.get(key) or {}
            if isinstance(value,str) and value.strip().casefold() in ('n/a','unknown','unreadable') and not cell.get('evidence'):
                warnings.append(f'第 {i} 行 {key} 是无法定位的占位候选；原始候选保留')
                if key=='item_code':code=None
                elif key=='description':description=None
                else:unit=None
        if code is None:warnings.append(f'第 {i} 行 Code 未识别，不能认定票面缺失或生成 GSCode')
        from .fast_policy import english_text
        if description and not english_text(str(description)):warnings.append(f'第 {i} 行英文 Description 未确定，原始候选保留');description=None
        if unit and not str(unit).isascii():warnings.append(f'第 {i} 行英文 Unit 未确定，原始候选保留');unit=None
        if not description:warnings.append(f'第 {i} 行 Description 缺失')
        price,pfmt=_number(_field(item,'unit_price'),f'第 {i} 行 Unit Price',warnings)
        qty,qfmt=_number(_field(item,'quantity'),f'第 {i} 行 Quantity',warnings)
        # Apply D=1 only after explicit confirmation; J is the original unit.
        row=[None]*COLUMN_COUNT;row[0:5]=[i,code,description,1,price];row[9]=unit;row[16]=qty
        rows.append(row);formats.append((pfmt,qfmt))
    return rows,formats

def _validate(path,headers,rows,formats,identity):
    book=load_workbook(path,read_only=True,data_only=False)
    try:
        sheet=book.worksheets[0]
        if sheet.max_column!=COLUMN_COUNT or sheet.max_row!=len(rows)+1 or book.properties.keywords!=identity or sheet.title!='DRAFT-NOT-FOR-IMPORT':raise ValueError('草稿标记或维度错误')
        if [c.value for c in next(sheet.iter_rows(min_row=1,max_row=1))]!=headers:raise ValueError('草稿标题不匹配')
        for n,(actual,expected) in enumerate(zip(sheet.iter_rows(min_row=2),rows)):
            for col,(cell,value) in enumerate(zip(actual,expected),1):
                if col not in ALLOWED_COLUMNS and cell.value is not None:raise ValueError('禁填列不为空')
                if cell.data_type=='f':raise ValueError('草稿包含公式')
                if col in (5,17) and value is not None:
                    if Decimal(str(cell.value))!=Decimal(str(value)):raise ValueError('数字读取不一致')
                elif cell.value!=value:raise ValueError('单元格读取不一致')
            for col,fmt in ((5,formats[n][0]),(17,formats[n][1])):
                if fmt and actual[col-1].number_format!=fmt:raise ValueError('数值显示精度不一致')
    finally:book.close()

def write_draft(*,company,invoice_root,output_root,reference_root,template,source,candidate,local=None,allow_synthetic=False,prompt_version=None,new_request=False,mapping_confirmed=False):
    """Write one named draft atomically; never allocates or produces official files."""
    root=Path(invoice_root).resolve(strict=True);source=Path(source).resolve(strict=True)
    if not source.is_relative_to(root):raise ValueError('原件不属于当前扫描目录')
    digest=sha256(source.read_bytes()).hexdigest()
    if str(candidate.get('company_id'))!=str(company) or candidate.get('sha256')!=digest or (candidate.get('simulated') and not allow_synthetic):raise ValueError('AI 候选公司、PDF 哈希或真实性不符')
    if candidate.get('provider') not in ('gemini','deepseek') or not candidate.get('model'):raise ValueError('缺少可追溯的真实模型信息')
    if not isinstance(candidate.get('items'),list) or not candidate['items']:raise ValueError('没有商品候选')
    with pymupdf.open(source) as pdf:pages=len(pdf)
    if sorted(candidate.get('selected_pages',[]))!=list(range(1,pages+1)):raise ValueError('AI 候选未覆盖全部页面')
    if local is not None and (str(local.get('company_id'))!=str(company) or local.get('sha256')!=digest):raise ValueError('OCR 候选公司或哈希不符')
    output=validate_output(Path(output_root),root,Path(reference_root) if reference_root else None);headers=inspect_template(Path(template))['headers']
    warnings=[('当前提示词提取结果仍为候选；仅诊断草稿，不可直接导入' if prompt_version else '历史 AI 提取的提示词版本未验证；仅诊断草稿，不可直接导入'),'尚未证明全部票面数据准确；保留候选及来源']
    if not mapping_confirmed:warnings.append('D / J 单位映射尚未完成正式导入约定验证')
    if local is None:warnings.append('本地 OCR 结果缺失')
    else:
        from .ui.compare_candidates import match_rows,comparison_value
        mapping=match_rows(local.get('items',[]),candidate['items'])
        if len(mapping)!=len(candidate['items']) or len(mapping)!=len(local.get('items',[])):warnings.append('OCR 与 AI 的商品行未全部可靠关联')
        for ai,loc in ((j,i) for i,(j,reason) in mapping.items()):
            for key in ('item_code','quantity','unit_price'):
                a=_field(candidate['items'][ai],key);b=_field(local['items'][loc],key)
                if a is not None and b is not None and comparison_value(a,key)!=comparison_value(b,key):warnings.append(f'第 {ai+1} 行 {key} 的 OCR 与 AI 候选冲突')
    rows,formats=_expected(candidate,warnings,mapping_confirmed)
    identity_parts=[VERSION,'erp-a-q-v2-english',str(company),digest,candidate,headers]
    if prompt_version:identity_parts.append(prompt_version)
    if mapping_confirmed:identity_parts.append('user-confirmed-D1-J-original-unit')
    payload=json.dumps(identity_parts,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode('utf8')
    identity=sha256(payload).hexdigest();relative=source.relative_to(root)
    base=(output/('company-'+sha256(str(company).encode()).hexdigest()[:16])/'DRAFT-NOT-FOR-IMPORT'/relative.parent).resolve()
    if not base.is_relative_to(output.resolve()):raise ValueError('输出路径越界')
    target=base/(source.name+'.'+identity[:16]+'.DRAFT-NOT-FOR-IMPORT.xlsx')
    base.mkdir(parents=True,exist_ok=True)
    if target.exists():_validate(target,headers,rows,formats,identity);reused=True
    else:
        book=Workbook();sheet=book.active;sheet.title='DRAFT-NOT-FOR-IMPORT'
        book.properties.title='DRAFT - NOT FOR IMPORT / 未经核实不可导入';book.properties.keywords=identity
        sheet.append(headers)
        for row in rows:sheet.append(row)
        for row in sheet.iter_rows():
            for cell in row:
                if isinstance(cell.value,str):cell.data_type='s'
        for i,(price_format,qty_format) in enumerate(formats,2):
            if price_format:sheet.cell(i,5).number_format=price_format
            if qty_format:sheet.cell(i,17).number_format=qty_format
        fd,temp=tempfile.mkstemp(prefix='.draft-',suffix='.xlsx',dir=base);os.close(fd);tmp=Path(temp)
        try:
            book.save(tmp);book.close();_validate(tmp,headers,rows,formats,identity)
            # Windows rename fails when the destination exists and is atomic on
            # the same volume, including filesystems without hard-link support.
            if os.name=='nt':os.rename(tmp,target)
            else:os.link(tmp,target)
        finally:
            book.close();tmp.unlink(missing_ok=True)
        _validate(target,headers,rows,formats,identity);reused=False
    return dict(source=str(source),sha256=digest,pages=pages,model=candidate['model'],provider=candidate['provider'],
                output=str(target),output_sha256=sha256(target.read_bytes()).hexdigest(),rows=len(rows),warnings=list(dict.fromkeys(warnings)),
                complete_for_import=False,reviewed=False,reused=reused,code_allocations=0,prompt_version=prompt_version or '历史版本未知',
                source_kind='合成测试，非真实 API' if candidate.get('simulated') else '本次真实 API 候选' if new_request else '先前真实 API 候选；本次没有请求',cost_center_candidate=source.parent.name,mapping_confirmed=mapping_confirmed)

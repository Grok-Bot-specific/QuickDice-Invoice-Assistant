"""Read-only review readiness diagnostics; does not reserve codes or export."""
from pathlib import Path
from hashlib import sha256
from .ocr.provenance import confirmation_valid
from .review_export import signature,code_signature,make_item,preview_codes
from .scanner import validate_output
from .excel import inspect_template
from .code_resolution import resolve

HEADERS=('supplier_invoice_no','invoice_date','supplier_name','supplier_vat_number','currency','amount_before_tax','vat_amount','invoice_total')
ITEMS=('description','quantity','unit_price','uom','line_amount','vat')

def check(store,company,config,document,truth,rows,*,dirty=False):
    issues=[]
    def fail(field,reason,row=None):issues.append(dict(field=field,row=row,reason=reason))
    if not document or str(document.get('company_id'))!=str(company):return [dict(field='company',row=None,reason='发票不属于当前公司')]
    source=Path(document['source_pdf'])
    try:
        root=Path(config.invoice_root).resolve(strict=True)
        if not source.is_file() or not source.resolve().is_relative_to(root) or sha256(source.read_bytes()).hexdigest()!=document['sha256']:
            fail('source_pdf','原 PDF 缺失、公司目录不匹配或哈希变化')
        validate_output(Path(config.output_root),root,Path(config.reference_root) if config.reference_root else None)
    except (OSError,ValueError) as exc:fail('directory',str(exc))
    try:
        if not config.template_path:raise ValueError('尚未配置原始模板')
        inspect_template(Path(config.template_path))
    except (OSError,ValueError,IndexError) as exc:fail('template',str(exc))
    if dirty:fail('truth','存在尚未保存的人工核对')
    if not truth or truth.get('sha256')!=document['sha256']:
        fail('truth','缺少与当前 PDF 匹配的人工确认记录');return issues
    for key in HEADERS:
        cell=truth.get('fields',{}).get(key,{})
        if not confirmation_valid(cell,document) or cell.get('value') in (None,''):fail(key,'需要有原图证据的人工确认')
    count=truth.get('row_count',{})
    if not count.get('confirmed') or not str(count.get('reviewer','')).strip() or not count.get('confirmed_at') or count.get('value')!=len(rows):fail('row_count','票面商品行数未人工确认或与导出列表不一致')
    if len(rows)!=len(document.get('items',[])):fail('items','导出列表未包含全部识别商品候选，须先解决遗漏或误检')
    seen=set()
    for pos,row in enumerate(rows,1):
        key=row.get('id');values=row.get('values',{});confirmation=row.get('confirmation') or {}
        if key in seen:fail('items','重复商品行',pos)
        seen.add(key)
        if not confirmation.get('reviewer') or not confirmation.get('time') or confirmation.get('signature')!=signature(values) or confirmation.get('code_signature')!=code_signature(row):fail('row_confirmation','商品或 Code 来源尚未核对，或核对后内容已改变',pos)
        try:make_item(values,row.get('group',''))
        except ValueError as exc:fail('item',str(exc),pos)
        try:
            if not isinstance(key,str) or not key.isdecimal():raise ValueError('invalid row identity')
            index=int(key);truth_row=truth['items'][index]
        except (ValueError,TypeError,IndexError,KeyError):fail('row_mapping','不能关联人工核对行',pos);continue
        if not confirmation_valid(truth_row.get('__row__',{}),document):fail('row_evidence','商品行缺少已确认的原图位置',pos)
        for name in ITEMS:
            cell=truth_row.get(name,{})
            if not confirmation_valid(cell,document):fail(name,'字段或票面缺失状态尚未对照原图确认',pos);continue
            if str(cell.get('value') or '')!=str(values.get(name) or ''):fail(name,'导出候选与人工核实票面值不同',pos)
        code_cell=truth_row.get('item_code',{})
        if not confirmation_valid(code_cell,document):fail('item_code','Code 或票面缺失状态尚未对照原图确认',pos)
        else:
            try:
                chosen=resolve(row);printed=code_cell.get('value')
                if chosen['source']=='generated':
                    if printed not in (None,'') or row.get('code_choice',{}).get('mode')!='absent':fail('item_code','未确认票面无 Code，禁止替代编号',pos)
                elif chosen['code']!=printed:fail('item_code','最终 Code 与人工确认的票面值不同',pos)
            except ValueError as exc:fail('item_code',str(exc),pos)
    if rows:
        for pos,result in enumerate(preview_codes(store,company,rows),1):
            if result['error']:fail('code',result['error'],pos)
    return issues

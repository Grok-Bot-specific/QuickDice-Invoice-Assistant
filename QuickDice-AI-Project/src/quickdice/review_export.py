"""Explicitly reviewed item-only DRY_RUN export, separate from PDF/OCR values."""
from dataclasses import replace
from decimal import Decimal
import hashlib,json,re,unicodedata
from pathlib import Path
from .domain import InvoiceItem,StockRule,increment_code
from .scanner import validate_output,ScannedInvoice,mirrored_path
from .excel import export_items,validate_export
from .code_resolution import resolve,code_signature


def signature(values):return hashlib.sha256(json.dumps(values,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def decimal_value(text):
    text=''.join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in str(text)).strip().replace('٫','.').replace('٬',',')
    if ',' in text:
        if not re.fullmatch(r'[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?',text):raise ValueError('数字分隔符不明确，请对照原件核对')
        text=text.replace(',','')
    if not re.fullmatch(r'[+-]?\d+(?:\.\d+)?',text):raise ValueError('数量或单价缺失/无法可靠读取')
    number=Decimal(text)
    if len(number.as_tuple().digits)>15:raise ValueError('Excel 数值有效位超过 15 位，禁止静默舍入')
    return number


def is_item(values):
    description=re.sub(r'\s+',' ',str(values.get('description') or '')).strip().casefold()
    if not description:return False
    if re.match(r'^(?:remarks|notes?)\s*[:：]',description):return False
    return not bool(re.fullmatch(r'(?:slno|description|remarks|notes?|total|grand total|sub\s*total|vat(?: total)?|tax(?: total)?|الإجمالي|المجموع)(?:\s*[:：]?\s*[\d.,% ]+)?',description))


def make_item(values,group):
    if not is_item(values):raise ValueError('标题、合计、VAT 汇总或备注行不得导出')
    if any(values.get(k) is None or not str(values.get(k)).strip() for k in ('uom','unit')):raise ValueError('UoM / Unit 缺失，请对照原件或明确 ERP 映射后核对')
    item=InvoiceItem(values.get('description',''),values.get('uom',''),decimal_value(values.get('unit_price','')),values.get('uom',''),decimal_value(values.get('quantity','')),group)
    item.validate();return item


def preview_codes(store,company,rows,task_id=None,revision=None):
    rules={r['name']:r for r in store.stock_rules(company)};offsets={};result=[];seen=set()
    with store.connection() as db:
        allocations={r['item_key']:dict(r) for r in db.execute("SELECT * FROM code_allocations WHERE company_id=? AND task_id=? AND mode='DRY_RUN'",(company,task_id or ''))}
        used={r[0] for r in db.execute("SELECT code FROM code_allocations WHERE company_id=? AND mode='DRY_RUN'",(company,))}
        bindings={r['key']:json.loads(r['value']) for r in db.execute('SELECT key,value FROM metadata WHERE key LIKE ?', (f'review-bind:{company}:{task_id}:%',))} if task_id and revision is not None else {}
        retired={r[0] for r in db.execute("SELECT item_key FROM code_allocation_status WHERE company_id=? AND task_id=? AND status!='active'",(company,task_id or ''))}
        used.update(r[0] for r in db.execute('SELECT code FROM review_code_adoptions WHERE company_id=?',(company,)))
    printed=set()
    for row in rows:
        try:
            chosen=resolve(row)
            if chosen['source'] in ('printed','manual'):printed.add(chosen['code'])
        except ValueError:pass
    for row in rows:
        group=row['group'];rule=rules.get(group);key=row['allocation_key']
        try:
            chosen=resolve(row)
            if chosen['source'] in ('printed','manual'):
                result.append(dict(code=chosen['code'],status=chosen['status'],source=chosen['source'],error='',evidence=row.get('code_context',{}).get('evidence',[]),retiring=key in allocations));continue
            if not rule:raise ValueError('未选择或已归档 Stock Group')
            StockRule(group,bool(rule['enabled']),rule['replacement'],rule['start_code']).validate()
            if not rule['enabled'] and not any(r['name']==rule['replacement'] and r['enabled'] for r in rules.values()):raise ValueError('替代分组无效')
            if rule['enabled']:
                raise ValueError('票面已确认无 Code，但本组没有有效生成规则；最终 Code 留空，需人工处理')
            else:
                target=rules.get(rule['replacement'])
                if not target or not target['enabled']:raise ValueError('替代分组无效')
                old=allocations.get(key)
                if old:
                    if key in retired:raise ValueError('旧 GSCode 已因采用票面/人工 Code 停用，不能重新使用')
                    if revision is not None and bindings.get(f'review-bind:{company}:{task_id}:{key}')!=dict(revision=revision,signature=signature(row['values'])):raise ValueError('已预约商品内容或识别版本发生变化，需人工关联核对；不消耗新编号')
                    if old['original_group']!=group or old['selected_group']!=rule['replacement']:raise ValueError('历史预约与当前规则冲突')
                    code=old['code']
                else:
                    offset=offsets.get(group,0);code=increment_code(rule['start_code'],rule['next_offset']+offset);offsets[group]=offset+1
                    if code in used:raise ValueError('GSCode 已被其他行或分组占用')
                if code in printed:raise ValueError('GSCode 与本批票面/人工 Code 冲突')
                if code in seen:raise ValueError('GSCode 重复')
                seen.add(code)
            result.append(dict(code=code,status='分组生成 · 已有模拟预约' if key in allocations else '分组生成 · 仅预览，未占号',source='generated',error=''))
        except ValueError as exc:result.append(dict(code='',status='待核对',source='pending',error=str(exc)))
    return result


def export_review(store,company,config,source,sha,revision,rows,*,simulated=False):
    """rows are explicitly human-confirmed snapshots; allocation is DRY_RUN only."""
    source=Path(source).resolve();root=Path(config.invoice_root).resolve(strict=True)
    if not source.is_file() or not source.is_relative_to(root):raise ValueError('发票不在当前公司已配置的扫描根目录中')
    if hashlib.sha256(source.read_bytes()).hexdigest()!=sha:raise ValueError('原始 PDF 已变更，暂停导出')
    output=validate_output(Path(config.output_root),root,Path(config.reference_root) if config.reference_root else None)
    if not rows:raise ValueError('没有已核对商品行')
    items=[]
    active_groups={r['name'] for r in store.stock_rules(company)}
    for row in rows:
        if row['group'] not in active_groups:raise ValueError('请选择本公司有效的原 Stock Group；编码识别不会自动修改分组')
        confirmation=row.get('confirmation') or {}
        if not confirmation.get('reviewer') or confirmation.get('signature')!=signature(row['values']) or confirmation.get('code_signature')!=code_signature(row):raise ValueError('存在未核对或修改后未重新核对的商品行 / Code 来源')
        items.append(make_item(row['values'],row['group']))
    store.enqueue(company,root,[ScannedInvoice(source,source.relative_to(root),source.parent.name,sha)])
    task=next(t for t in store.tasks(company) if Path(t['source'])==source and t['fingerprint']==sha and Path(t['scan_root'])==root)
    if task['status']=='DUPLICATE':raise ValueError('重复文件任务，须人工核查，不能直接导出')
    previews=preview_codes(store,company,rows,task['id'],revision)
    if any(p['error'] for p in previews):raise ValueError('; '.join(p['error'] for p in previews if p['error']))
    coded=[]
    for row,item,preview in zip(rows,items,previews):
        if preview['source'] in ('printed','manual'):
            code=preview['code'];store.adopt_review_code(company,task['id'],row['allocation_key'],revision,preview['source'],code,row['confirmation']['reviewer'])
        else:selected,code=store.allocate_stock(company,task['id'],row['allocation_key'],row['group'],binding=dict(revision=revision,signature=signature(row['values'])))
        coded.append(replace(item,code=code))
    batch=output/f'company-{company}'/f'DRY-RUN-REVIEW-{sha[:12]}'
    path=mirrored_path(batch,source.relative_to(root),'.review.dryrun.xlsx')
    if not path.resolve().is_relative_to(output):raise ValueError('输出路径越界')
    result=export_items(path,coded,Path(config.template_path) if config.template_path else None,data_origin='synthetic' if simulated else 'reviewed_pdf')
    validate_export(path,len(coded))
    result.update(data_origin='controlled_fixture' if simulated else 'reviewed_pdf_items',erp_written=False,invoice_approved=False)
    store.log(company,'已导出经人工核对的商品行，仅 Dry Run；发票整体未确认','INFO','REVIEW_EXPORT',dict(path=str(path),rows=len(rows),sha=sha))
    return result

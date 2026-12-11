"""Read-only AI/OCR candidate comparison; no values are selected or corrected."""
from .ui.compare_candidates import comparison_value,match_rows

HEADERS=(('supplier_invoice_no','invoice_info','supplier_invoice_no'),('invoice_date','invoice_info','invoice_date'),
         ('amount_before_tax','totals','amount_before_tax'),('vat_amount','totals','vat_amount'),('invoice_total','totals','invoice_total'))
LINE=(('item_code','code'),('description','original_description'),('quantity','quantity'),('unit_price','unit_price'),('uom','original_uom'),('line_amount','line_amount'))

def _status(a,b,key):
    if a is None and b is None:return 'both_missing'
    if a is None:return 'ai_missing'
    if b is None:return 'ocr_missing'
    if comparison_value(a,key)!=comparison_value(b,key):return 'conflict'
    return 'equal' if str(a)==str(b) else 'format_equal'

def compare(payload,local,candidate):
    if (str(local.get('company_id')),local.get('sha256'))!=(str(candidate.get('company_id')),candidate.get('sha256')):raise ValueError('公司或 PDF 哈希不一致')
    fields=[]
    for label,section,key in HEADERS:
        a=(payload.get(section) or {}).get(key);b=(local.get('fields',{}).get(label) or {}).get('value')
        fields.append(dict(field=label,ai=a,ocr=b,status=_status(a,b,label)))
    ai_items=payload.get('items',[]);ocr_items=local.get('items',[]);mapping=match_rows(ocr_items,candidate.get('items',[]));lines=[]
    for local_i,(ai_i,basis) in mapping.items():
        for key,ai_key in LINE:
            a=ai_items[ai_i].get(ai_key);b=(ocr_items[local_i].get(key) or {}).get('value')
            status=_status(a,b,key);note='可能是税前与含税列归属不同；需对照表头，不自动改值' if key=='line_amount' and status=='conflict' else ''
            lines.append(dict(ai_row=ai_i+1,ocr_row=local_i+1,field=key,ai=a,ocr=b,status=status,basis=basis,note=note))
    return dict(header=fields,line_comparison=lines,ai_rows=len(ai_items),ocr_rows=len(ocr_items),candidate_links=len(mapping),
                unassociated_ai_rows=[i+1 for i in range(len(ai_items)) if i not in {j for j,_ in mapping.values()}],
                count_status='same_count_not_proof' if len(ai_items)==len(ocr_items) else 'row_count_conflict',
                ocr_reused=True,automatic_overwrite=False,human_approved=False)

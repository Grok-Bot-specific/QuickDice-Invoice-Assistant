"""Independent, confirmed-only comparison. No candidate is promoted to ground truth."""
from copy import deepcopy
from ..ocr.schema import BASIC_FIELDS
from ..ocr.ground_truth import ITEM_LABELS
from ..ocr.evaluation import comparable
from ..ocr.provenance import confirmation_valid


def box_for(item):
    tokens=[t for field in item.values() if isinstance(field,dict) for t in field.get('evidence',[])]
    if not tokens:return None
    pages={t['page'] for t in tokens}
    if len(pages)!=1:return None
    return tokens[0]['page'],[min(t['box'][0] for t in tokens),min(t['box'][1] for t in tokens),max(t['box'][2] for t in tokens),max(t['box'][3] for t in tokens)]


def row_mapping(predicted,truth,document):
    """One-to-one geometry mapping, never positional matching of unrelated rows."""
    candidates=[box_for(row) for row in predicted.get('items',[])];used=set();mapping={}
    for i,row in enumerate(truth.get('items',[])):
        label=row.get('__row__',{})
        if not confirmation_valid(label,document):continue
        a=label.get('bbox')
        if not a:continue
        scores=[]
        for j,entry in enumerate(candidates):
            if j in used or not entry or entry[0]!=label['page']:continue
            b=entry[1];area=max(0,min(a[2],b[2])-max(a[0],b[0]))*max(0,min(a[3],b[3])-max(a[1],b[1]))
            union=(a[2]-a[0])*(a[3]-a[1])+(b[2]-b[0])*(b[3]-b[1])-area
            scores.append((area/union if union else 0,j))
        score,j=max(scores,default=(0,None))
        if score>=.3:mapping[i]=j;used.add(j)
    return mapping


def evaluate(document,predicted,truth):
    if not(document['sha256']==predicted['sha256']==truth['sha256']) or str(document['company_id'])!=str(predicted['company_id']):raise ValueError('评估样本或公司不一致')
    fields={};unconfirmed=[]
    for key in BASIC_FIELDS:
        cell=truth.get('fields',{}).get(key,{})
        assessed=confirmation_valid(cell,document)
        actual=predicted.get('fields',{}).get(key,{}).get('value')
        equal=comparable(actual,key)==comparable(cell.get('value'),key)
        # The reviewer confirms BOTH the literal date excerpt and structured value.
        # Accept that exact verified literal; never infer D/M order from two candidates.
        if key=='invoice_date' and actual is not None and cell.get('original_value'):
            equal=equal or comparable(actual,key)==comparable(cell['original_value'],key)
        fields[key]=dict(assessed=assessed,correct=equal if assessed else None)
        if not assessed:unconfirmed.append(key)
    mapping=row_mapping(predicted,truth,document);items={}
    for key in ITEM_LABELS:
        results=[]
        for i,row in enumerate(truth.get('items',[])):
            cell=row.get(key,{})
            if not confirmation_valid(cell,document):continue
            j=mapping.get(i)
            results.append(j is not None and comparable(predicted['items'][j].get(key,{}).get('value'),key)==comparable(cell.get('value'),key))
        items[key]=dict(assessed=len(results),correct=sum(results),accuracy=sum(results)/len(results) if results else None)
    rows=truth.get('items',[]);count=truth.get('row_count',{})
    row_confirmed=bool(rows) and count.get('confirmed') is True and count.get('value')==len(rows) and all(confirmation_valid(r.get('__row__',{}),document) for r in rows)
    complete=not unconfirmed and row_confirmed and all(v['assessed']==len(rows) for v in items.values())
    all_correct=complete and all(v['correct'] for v in fields.values()) and all(v['accuracy']==1 for v in items.values()) and len(mapping)==len(rows)==len(predicted.get('items',[]))
    return dict(fields=fields,unconfirmed_fields=unconfirmed,items=items,row_matches=mapping,
        line_recall=len(mapping)/len(rows) if row_confirmed else None,
        full_invoice_assessed=complete,full_invoice_extraction_usable=all_correct if complete else None,
        human_financial_acceptance_required=True,elapsed_seconds=predicted.get('elapsed_seconds'),usage=predicted.get('usage'),
        estimated_cost_usd=predicted.get('estimated_cost_usd'),cost_is_billing_invoice=False)


def compare(document,vision,truth):
    if vision.get('simulated'):raise ValueError('模拟结果不能进入真实模型准确率评估')
    local=deepcopy(document)
    local['elapsed_seconds']=sum(p.get('elapsed',0) for p in document.get('pages',[]))
    return dict(local_ocr=evaluate(document,local,truth),vision_ai=evaluate(document,vision,truth),
        note='只统计独立人工确认范围；行框 IoU≥0.3 一对一对应。耗时口径：本地保留页面识别耗时；视觉为生成请求耗时，预检另见台账。费用为用量×已核对单价估计，非账单。')

"""Human annotation/evaluation only. This module is NEVER imported by OCR/extraction."""
from datetime import datetime,timezone,timedelta
import json
from pathlib import Path
import uuid
from .schema import BASIC_FIELDS
from .evaluation import comparable
from .provenance import confirmation_valid

ITEM_LABELS=('description','quantity','unit_price','uom','unit','line_amount','discount','vat_rate','vat','gross_amount','item_code')
METRICS=('supplier_invoice_no','invoice_date','supplier_name','supplier_vat_number','invoice_total')


def now():return datetime.now(timezone.utc).astimezone(timezone(timedelta(hours=3))).isoformat()


def label(field):
    evidence=field.get('evidence',[])
    if not evidence and field.get('candidate_records'):
        evidence=field['candidate_records'][0].get('evidence',[])
    return dict(value=field.get('value'),original_value=' '.join(t['text'] for t in evidence),
        page=evidence[0]['page'] if evidence else None,evidence=evidence,confirmed=False,reviewer='',
        source_status='ocr_evidence' if evidence else 'source_missing',pdf_verified_value=None,human_confirmed_value=None,structured_candidate_value=field.get('value'),
        ocr_raw_value=[t.get('raw_text') or t['text'] for t in evidence],
        candidate_records=field.get('candidate_records',[]),
        candidate_source='unverified OCR/layout proposal',confirmed_at=None)


def candidate_workspace(document):
    items=[]
    for item in document['items']:
        labels={key:label(item.get(key,{})) for key in ITEM_LABELS}
        evidence=[t for field in item.values() for t in field.get('evidence',[])]
        box=[min(t['box'][0] for t in evidence),min(t['box'][1] for t in evidence),max(t['box'][2] for t in evidence),max(t['box'][3] for t in evidence)] if evidence else None
        labels['__row__']=dict(value=item.get('serial_no',{}).get('value'),original_value=item.get('description',{}).get('value'),
            page=evidence[0]['page'] if evidence else None,bbox=box,evidence=evidence,confirmed=False,reviewer='',candidate_source='unverified row location')
        items.append(labels)
    return dict(schema_version='ground-truth-2a1',sha256=document['sha256'],pdf=document['source_pdf'],
        fields={key:label(document['fields'].get(key,{})) for key in BASIC_FIELDS},
        items=items,
        row_count=dict(value=len(document['items']),confirmed=False,reviewer='',pages=[p['number'] for p in document['pages']]),
        confirmed=False,reviewer='',items_confirmed=False,
        note='候选不是标准答案；逐字段/逐行由用户对照原件确认。只有明确确认的范围进入准确率统计。')


def save_workspace(path,data):
    from .pipeline import atomic_json
    path=Path(path)
    if path.exists():
        old=json.loads(path.read_text('utf-8'))
        if old['sha256']!=data['sha256']:raise ValueError('标准答案 PDF 哈希不匹配')
        history=path.parent/'history'/path.stem/(datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')+'-'+uuid.uuid4().hex[:8]+'.json')
        atomic_json(history,old)
    atomic_json(path,data)


def evaluate_scopes(predicted,truth):
    if truth['sha256']!=predicted['sha256']:raise ValueError('标准答案 PDF 哈希不匹配')
    fields={}
    for key in METRICS:
        expected=truth['fields'].get(key,{})
        confirmed=confirmation_valid(expected,predicted) and expected.get('value') not in (None,'')
        actual=predicted['fields'].get(key,{}).get('value')
        fields[key]=dict(assessed=confirmed,correct=(comparable(actual,key)==comparable(expected.get('value'),key)) if confirmed else None,
            predicted=actual,expected=expected.get('value') if confirmed else None,reviewer=expected.get('reviewer') if confirmed else None)
    count=truth.get('row_count',{})
    count_confirmed=count.get('confirmed') is True and bool(count.get('reviewer'))
    item_metrics={}
    for key in ITEM_LABELS:
        details=[]
        for i,item in enumerate(truth.get('items',[])):
            expected=item.get(key,{})
            if not confirmation_valid(expected,predicted):continue
            actual=predicted['items'][i].get(key,{}).get('value') if i<len(predicted['items']) else None
            details.append(comparable(actual,key)==comparable(expected.get('value'),key))
        item_metrics[key]=dict(confirmed_cells=len(details),correct=sum(details),accuracy=sum(details)/len(details) if details else None)
    all_items=truth.get('items_confirmed') is True and all(confirmation_valid(c,predicted) for item in truth.get('items',[]) for c in item.values())
    row_labels=[item.get('__row__',{}) for item in truth.get('items',[])]
    recall=None
    if count_confirmed and len(row_labels)==count.get('value') and row_labels and all(confirmation_valid(r,predicted) and r.get('bbox') for r in row_labels):
        predicted_rows=[]
        for item in predicted['items']:
            ts=[t for field in item.values() for t in field.get('evidence',[])]
            if ts:predicted_rows.append((ts[0]['page'],[min(t['box'][0] for t in ts),min(t['box'][1] for t in ts),max(t['box'][2] for t in ts),max(t['box'][3] for t in ts)]))
        used=set();matched=0
        for row in row_labels:
            a=row['bbox'];best=None;score=0
            for index,(page,b) in enumerate(predicted_rows):
                if index in used or page!=row['page']:continue
                intersection=max(0,min(a[2],b[2])-max(a[0],b[0]))*max(0,min(a[3],b[3])-max(a[1],b[1]))
                union=(a[2]-a[0])*(a[3]-a[1])+(b[2]-b[0])*(b[3]-b[1])-intersection
                iou=intersection/union if union>0 else 0
                if iou>score:best=index;score=iou
            if best is not None and score>=.3:used.add(best);matched+=1
        recall=matched/len(row_labels)
    complete=all(f['assessed'] for f in fields.values()) and all_items and count_confirmed
    line_fields_correct=all(m['confirmed_cells'] and m['accuracy']==1 for m in item_metrics.values())
    return dict(fields=fields,items=item_metrics,
        line_count=dict(assessed=count_confirmed,predicted=len(predicted['items']),expected=count.get('value') if count_confirmed else None,
            exact=len(predicted['items'])==count.get('value') if count_confirmed else None),
        line_detection_recall=recall,
        invoice_usability='needs_review' if not complete else 'eligible_for_manual_acceptance' if all(f['correct'] for f in fields.values()) and line_fields_correct and recall==1 and len(predicted['items'])==count['value'] and not any(c['status'] in ('suspicious','unresolved') for c in predicted.get('checks',[])) else 'failed_checks',
        note='行数一致不等于逐行检出正确；未确认的字段/商品格不计准确率，未确认完整行时不报告检出率。')

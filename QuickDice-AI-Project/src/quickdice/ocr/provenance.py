"""Source separation. Candidate, verified, manual, calculated and ERP layers never merge."""
from copy import deepcopy


def valid_box(box):
    return isinstance(box,list) and len(box)==4 and all(isinstance(v,(int,float)) for v in box) and 0<=box[0]<box[2]<=1 and 0<=box[1]<box[3]<=1


def confirmation_valid(cell, document):
    """A legacy checkmark or a numeric checkpoint is not located PDF confirmation."""
    page=cell.get('page')
    pages={p['number'] for p in document.get('pages',[])}
    located=valid_box(cell.get('bbox')) or any(t.get('page')==page and valid_box(t.get('box')) for t in cell.get('evidence',[]))
    return bool(cell.get('confirmed') is True and cell.get('reviewer','').strip() and cell.get('confirmed_at')
        and cell.get('confirmation_source')=='human_annotation_ui' and cell.get('page_confirmed') is True
        and cell.get('source_sha256')==document['sha256'] and type(page) is int and page in pages and located)


def audit_confirmations(truth,document):
    """Copy only; retain legacy claims in a separate audit record, never invent proof."""
    result=deepcopy(truth)
    for cell in [*result.get('fields',{}).values(),*(c for row in result.get('items',[]) for c in row.values())]:
        if cell.get('confirmed') and not confirmation_valid(cell,document):
            cell.setdefault('legacy_confirmation',deepcopy(cell))
            cell['confirmed']=False
            cell['source_status']='needs_pdf_location_confirmation'
    result['items_confirmed']=bool(result.get('items')) and all(confirmation_valid(c,document) for row in result['items'] for c in row.values())
    result['confirmed']=bool(result.get('fields')) and all(confirmation_valid(c,document) for c in result['fields'].values()) and result['items_confirmed'] and result.get('row_count',{}).get('confirmed') is True
    return result


def isolate_sources(document):
    """Add a serialized contract without changing original candidate fields or tokens."""
    result=deepcopy(document)
    result['source_layers']={
        'ocr_raw':{'path':'pages[].tokens / embedded','mutable':False},
        'structured_candidates':{'path':'fields / items','confirmed':False},
        'pdf_verified':{'path':'fields/ items[].pdf_verified','requires_explicit_confirmation':True},
        'manual_corrections':{'store':'review.sqlite3 corrections','append_only':True},
        'calculation_references':{'path':'checks','read_only':True},
        'erp_authorized':{'path':'erp_values','separate_from_invoice':True}}
    for field in [*result.get('fields',{}).values(),*(f for row in result.get('items',[]) for f in row.values())]:
        values=set(field.get('candidates',[]))
        values.update(r['value'] for r in field.get('candidate_records',[]) if r.get('value') is not None)
        if field.get('value') is not None:values.add(field['value'])
        if len(values)>1:field['status']='candidate_conflict'
        elif field.get('status')!='confirmed':field['status']='needs_review'
    return result


def correction_overlay(records,document,revision):
    """Header edits survive rerecognition. Item edits require the same extraction revision.

    A changed row layout cannot safely reuse an old row index. Such records remain
    visible in the audit and pending list until a human maps them to a new row.
    """
    latest={};pending=[]
    for row in records:
        key=row['field']
        if not key.startswith('items.') and key in document['fields']:
            latest[key]=row['after_value']
        elif row.get('revision')==revision:
            latest[key]=row['after_value']
        else:pending.append(row)
    return latest,pending


def import_comparison(prepared,observed):
    """Pure future adapter guard; never performs an ERP operation or replacement."""
    differences={k:{'prepared':prepared.get(k),'observed':observed.get(k)} for k in ('Code','Description') if prepared.get(k)!=observed.get(k)}
    return {'status':'paused_manual' if differences else 'comparison_only','differences':differences,'automatic_replacement':False,'erp_write':False}

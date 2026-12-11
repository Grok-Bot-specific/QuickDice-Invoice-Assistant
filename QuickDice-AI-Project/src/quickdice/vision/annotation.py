"""Explicit human row action, independent from all OCR/AI invocation paths."""
from copy import deepcopy
from ..ocr.ground_truth import ITEM_LABELS,now
from ..ocr.provenance import confirmation_valid


def confirm_row(workspace,index,document,reviewer,updates,reason):
    if not reviewer.strip():raise ValueError('逐行确认必须填写确认者姓名')
    result=deepcopy(workspace);item=result['items'][index];row=item.get('__row__',{})
    proof=dict(row,confirmed=True,reviewer=reviewer.strip(),confirmed_at=now(),confirmation_source='human_annotation_ui',page_confirmed=True,source_sha256=document['sha256'])
    if not confirmation_valid(proof,document) or not proof.get('bbox'):raise ValueError('先框选或核对该商品行的原图来源区域')
    for key in ITEM_LABELS:
        cell=item[key];value=updates.get(key,cell.get('value'))
        if value!=cell.get('value') and not reason.strip():raise ValueError('修改商品值必须填写原因')
        before=deepcopy(cell)
        if value!=cell.get('value'):cell['edited_by_user']=True
        cell.setdefault('structured_candidate_value',cell.get('value'))
        cell.update(value=value,pdf_verified_value=value,human_confirmed_value=value,confirmed=True,reviewer=proof['reviewer'],confirmed_at=proof['confirmed_at'],
            source_sha256=document['sha256'],confirmation_source='human_annotation_ui',page_confirmed=True,
            confirmation_scope='人工对照整行；空字段明确核实为原件未提供',confirmed_absent=value is None)
        if not confirmation_valid(cell,document):cell.update(page=proof['page'],bbox=proof['bbox'],source_status='human_pdf_row_review')
        cell.setdefault('edit_history',[]).append(dict(before=before.get('value'),after=value,reason=reason.strip() or '逐行对照原图确认（含空字段原件未提供）',time=proof['confirmed_at'],reviewer=proof['reviewer']))
    item['__row__']=proof
    return result

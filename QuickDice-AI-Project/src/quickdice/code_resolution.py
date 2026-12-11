"""Printed SKU first; missing OCR is never proof of absence. No normalization."""
import hashlib,json

def digest(value):return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False).encode()).hexdigest()

def code_signature(row):
    return digest(dict(group=row.get('group',''),context=row.get('code_context',{}),choice=row.get('code_choice',{}),printed=row['values'].get('item_code','')))

def resolve(row):
    field=row.get('code_context') or {};choice=row.get('code_choice') or {}
    current=row['values'].get('item_code')
    candidates=[]
    for value in [current]+field.get('candidates',[])+[c.get('value') for c in field.get('candidate_records',[])]:
        if isinstance(value,str) and value.strip() and value not in candidates:candidates.append(value)
    if choice:
        if not choice.get('reviewer','').strip() or not choice.get('reason','').strip():raise ValueError('Code 选择缺少核对人与理由')
        mode=choice.get('mode');value=choice.get('value','')
        if mode=='absent':
            if candidates and not choice.get('override_present'):raise ValueError('已有票面 Code 候选，不能当作不存在；请明确核对并说明误识别依据')
            return dict(source='generated',code='',status='已人工确认票面无 Code',candidates=candidates)
        if mode=='printed':
            if not value or value not in candidates:raise ValueError('所选票面 Code 不在保留的候选中')
            return dict(source='printed',code=value,status='票面提取',candidates=candidates)
        if mode=='manual' and isinstance(value,str) and value.strip():return dict(source='manual',code=value,status='人工填写',candidates=candidates)
        raise ValueError('最终 Code 缺失或选择方式无效')
    if field.get('source')=='manual' and isinstance(current,str) and current.strip():return dict(source='manual',code=current,status='人工填写',candidates=candidates)
    if len(candidates)>1:raise ValueError('票面 Code 存在冲突候选，请人工选择；禁止替代生成')
    from .code_quality import assessment
    quality=assessment(row);confirmation=row.get('confirmation') or {}
    previously_reviewed=bool(confirmation.get('reviewer') and confirmation.get('signature')==digest(row['values']) and confirmation.get('code_signature')==code_signature(row))
    if quality['kind'] in ('test_placeholder','unclear') and not previously_reviewed:
        raise ValueError('无法识别 · 待人工核对（'+quality['reason']+'；原 OCR 保留，不代表票面无 Code）')
    if isinstance(current,str) and current.strip():return dict(source='printed',code=current,status='票面提取',candidates=candidates)
    if field.get('presence')=='column_present':raise ValueError('票面有 Code 列但本行不可读取，禁止替代生成')
    raise ValueError('尚未确认票面是否有 Code；未读到不等于不存在')

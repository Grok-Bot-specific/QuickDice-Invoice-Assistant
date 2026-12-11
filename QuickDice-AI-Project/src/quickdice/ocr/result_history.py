"""Retain cross-run OCR conflicts. Never merge item rows by their numeric index."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from .provenance import isolate_sources


def retain_candidates(current,previous,snapshot):
    if (current['sha256'],current['company_id'])!=(previous['sha256'],previous['company_id']):
        raise ValueError('禁止跨 PDF 或公司合并识别候选')
    result=deepcopy(current)
    for key,old in previous.get('fields',{}).items():
        field=result['fields'].get(key)
        if field is None:continue
        records=old.get('candidate_records',[])+field.get('candidate_records',[])
        for origin in (old,field):
            if origin.get('value') is not None:
                records.append(dict(value=origin['value'],source='structured_ocr_revision',original_source=origin.get('source'),
                    evidence=deepcopy(origin.get('evidence',[])),confirmed=False))
        unique={json.dumps(record,ensure_ascii=False,sort_keys=True):record for record in records}
        field['candidate_records']=list(unique.values())
        field['candidates']=list(dict.fromkeys([*old.get('candidates',[]),*field.get('candidates',[]),
            *[r['value'] for r in records if r.get('value') is not None]]))
        if old.get('value')!=field.get('value'):
            field.setdefault('prior_values',[]).append(dict(value=old.get('value'),source=old.get('source'),
                evidence=deepcopy(old.get('evidence',[])),snapshot=str(snapshot),reason='previous unconfirmed OCR candidate; not a financial correction'))
            field['issues'].append('跨次识别结果不同；旧候选及来源已保存，等待人工核对')
    if previous.get('items')!=current.get('items'):
        result['issues'].append('跨次商品识别有变化；旧商品及来源保存在 '+str(snapshot)+'；不按旧行号自动合并或替换')
    result['previous_result']=str(snapshot)
    return isolate_sources(result)


def preserve_result(path,current):
    """Archive only changed extraction content; cached-flag-only reruns need no copy."""
    from .pipeline import atomic_json
    path=Path(path)
    if not path.exists():return current
    previous=json.loads(path.read_text('utf-8'))
    if (current['sha256'],current['company_id'])!=(previous['sha256'],previous['company_id']):
        raise ValueError('已有结果与当前 PDF/公司不一致，停止写入')
    def primary(document):
        return {k:[f.get('value'),f.get('source'),f.get('evidence')] for k,f in document.get('fields',{}).items()}
    def candidate_set(field):return {json.dumps(r,sort_keys=True,ensure_ascii=False) for r in field.get('candidate_records',[])}
    same=primary(previous)==primary(current) and previous.get('items')==current.get('items')
    known=all(candidate_set(f)<=candidate_set(previous['fields'].get(k,{})) for k,f in current.get('fields',{}).items())
    if same and known:
        # Keep prior conflicts across a cache-only replay without growing history.
        replay=deepcopy(current);replay['fields']=deepcopy(previous['fields'])
        if previous.get('previous_result'):replay['previous_result']=previous['previous_result']
        return isolate_sources(replay)
    digest=hashlib.sha256(path.read_bytes()).hexdigest()
    snapshot=path.parent/'history'/('invoice-'+digest+'.json')
    if not snapshot.exists():atomic_json(snapshot,previous)
    return retain_candidates(current,previous,snapshot)

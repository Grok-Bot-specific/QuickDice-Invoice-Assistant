"""Materialize read-only candidate comparison; never promotes a candidate to truth."""
from collections import Counter
from copy import deepcopy
from pathlib import Path
import hashlib,json
from .ocr.pipeline import atomic_json
from .ocr.schema import BASIC_FIELDS
from .ui.compare_candidates import rows as comparison_rows

def combine(paths,company,sha):
    parts=[json.loads(Path(p).read_text(encoding='utf-8')) for p in paths]
    if not parts:return None
    if any(str(p['company_id'])!=str(company) or p['sha256']!=sha or p.get('simulated') for p in parts):raise ValueError('禁止跨公司或模拟结果合并')
    combined=deepcopy(parts[0]);combined['items']=[];combined['selected_pages']=[]
    for part in parts:combined['items'].extend(part['items']);combined['selected_pages'].extend(part['selected_pages'])
    for key in BASIC_FIELDS:
        candidates=[p['fields'][key] for p in parts if p['fields'][key].get('value') is not None]
        values=list(dict.fromkeys(c['value'] for c in candidates))
        if len(values)>1:
            field=deepcopy(candidates[0]);field.update(value=None,status='candidate_conflict',candidates=values,confirmed=False,source_candidates=candidates)
            combined['fields'][key]=field
        elif candidates:combined['fields'][key]=deepcopy(candidates[0])
    combined.update(confirmed=False,simulated=False,status='needs_review',raw_response_gzip_files=[p.get('raw_response_gzip') for p in parts],
        extra_field_candidates_by_part=[p.get('extra_field_candidates',{}) for p in parts],cross_page_boundary='需要人工核实分段商品行' if len(parts)>1 else '整票一次读取，仍需人工核实')
    return combined

def materialize(journal,local_index,ledger=None):
    journal=Path(journal);state=json.loads(journal.read_text(encoding='utf-8'));local=json.loads(Path(local_index).read_text(encoding='utf-8'))
    if state.get('simulated') or str(state['company'])!=str(local['company']) or Path(state['root']).resolve()!=Path(local['root']).resolve():raise ValueError('批次公司或原始目录不一致')
    by_key={(r['relative_path'],r['sha256']):r for r in local['files']};records=[]
    for row in state['files']:
        prior=by_key.get((row['relative_path'],row['sha256']),{});local_path=prior.get('local',{}).get('rapid_en',{}).get('path');document=None
        if local_path and Path(local_path).is_file():
            document=json.loads(Path(local_path).read_text(encoding='utf-8'))
            if str(document['company_id'])!=str(state['company']) or document['sha256']!=row['sha256']:raise ValueError('本地 OCR 公司或哈希不一致')
        providers={};summary={}
        for name,result in row['providers'].items():
            candidates=[c.get('candidate') for c in result.get('calls',[]) if c.get('state')=='completed' and c.get('candidate')]
            combined=combine(candidates,state['company'],row['sha256'])
            if combined:
                encoded=json.dumps(combined,sort_keys=True,ensure_ascii=False).encode('utf-8');key=hashlib.sha256(encoded).hexdigest()
                target=journal.parent/'combined'/f'{key}.json'
                if not target.exists():atomic_json(target,combined)
                if ledger is not None:ledger.index_result(state['company'],row['sha256'],'phase24-'+state['id']+'-'+row['sha256']+'-'+name,name,combined['model'],target)
                providers[name]=combined
            serials=[r.get('serial_no',{}).get('value') for r in combined['items']] if combined else []
            counts=Counter(x for x in serials if x is not None)
            summary[name]=dict(status=result['status'],error=result.get('error'),candidate_path=str(target) if combined else None,
                items=len(combined['items']) if combined else None,pages_completed=result.get('pages_completed',[]),
                code_candidates=sum(1 for line in combined['items'] if line.get('item_code',{}).get('value') is not None) if combined else None,
                duplicate_serial_candidates=[k for k,v in counts.items() if v>1],calls=result.get('calls',[]))
        differences=[]
        if document:
            for item in comparison_rows(document,providers,{},{}):
                if '差异' in item['state'] or '缺失' in item['state'] or '不明确' in item['state']:
                    differences.append(dict(field=item['label'],state=item['state'],values=[c.get('value') for c in item['cells']]))
        records.append(dict(relative_path=row['relative_path'],source=row['source'],sha256=row['sha256'],pages=row['pages'],page_types=row['page_types'],
            local_path=local_path,local_items=len(document['items']) if document else None,providers=summary,differences=differences,
            status='failed' if any(v['status'] in ('failed','indeterminate','unsupported') for v in summary.values()) else 'running' if any(v['status']=='running' for v in summary.values()) else 'pending' if any(v['status']=='pending' for v in summary.values()) else 'needs_review',human_confirmed=False))
    return dict(id=state['id'],company=state['company'],root=state['root'],created=state['created'],models=state['models'],files=records,real_api=True,
        accuracy=None,accuracy_reason='没有逐项核实的完整人工标准答案',erp_write=False,financial_confirmed=False)

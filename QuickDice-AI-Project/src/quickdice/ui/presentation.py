"""Read-only UI projections: never merge candidates into original invoice data."""
from copy import deepcopy
from ..ocr.evaluation import comparable
from ..vision.evaluation import box_for


def overlap(a,b):
    if not a or not b or a[0]!=b[0]:return 0
    x,y=a[1],b[1]
    intersection=max(0,min(x[2],y[2])-max(x[0],y[0]))*max(0,min(x[3],y[3])-max(x[1],y[1]))
    union=(x[2]-x[0])*(x[3]-x[1])+(y[2]-y[0])*(y[3]-y[1])-intersection
    return intersection/union if union else 0


def value_view(local,visual,key):
    local=local or {};visual=visual or {}
    selected=local if local.get('value') is not None else visual if visual.get('value') is not None else local
    result=deepcopy(selected);result.setdefault('value',None);result.setdefault('evidence',[])
    conflict=local.get('value') is not None and visual.get('value') is not None and comparable(local['value'],key)!=comparable(visual['value'],key)
    result['source_candidates']={'local_ocr':deepcopy(local),'vision_ai':deepcopy(visual)}
    alternatives=local.get('candidate_records') or [{'value':v} for v in local.get('candidates',[])]
    meanings={comparable(v,key) for v in [local.get('value'),*[r.get('value') for r in alternatives]] if v is not None}
    legacy_conflict=local.get('status')=='candidate_conflict' and (len(meanings)>1 if alternatives else True)
    result['presentation_conflict']=conflict or legacy_conflict
    result['presentation_status']='不同候选，需核对' if result['presentation_conflict'] else '缺失，需核对' if result['value'] is None else '缺少原图定位' if not result['evidence'] else '待人工核对'
    return result


def project(document,vision=None):
    vision=vision or {}
    if vision and (vision.get('company_id'),vision.get('sha256'))!=(document['company_id'],document['sha256']):raise ValueError('禁止跨公司或PDF展示候选')
    fields={k:value_view(v,vision.get('fields',{}).get(k),k) for k,v in document['fields'].items()}
    local=document['items'];remote=vision.get('items',[]);matches={};used=set()
    for i,line in enumerate(local):
        options=[j for j,item in enumerate(remote) if overlap(box_for(line),box_for(item))>=.65]
        if len(options)==1:
            j=options[0]
            reverse=[n for n,other in enumerate(local) if overlap(box_for(other),box_for(remote[j]))>=.65]
            if len(reverse)==1:matches[i]=j;used.add(j)
    rows=[]
    for i,line in enumerate(local):
        remote_line=remote[matches[i]] if i in matches else {}
        rows.append(dict(local_index=i,visual_index=matches.get(i),unmatched=False,
            values={key:value_view(v,remote_line.get(key),key) for key,v in line.items()}))
    for j,line in enumerate(remote):
        if j not in used:rows.append(dict(local_index=None,visual_index=j,unmatched=True,
            values={key:value_view({},v,key) for key,v in line.items()}))
    return dict(fields=fields,items=rows,unmatched_visual_rows=len(remote)-len(used))

"""Exact page/region transfer scope; no extra OCR, pages or evidence crosses the grant."""
from ..ocr.provenance import valid_box

def validate(scope,pages):
    if scope is None:return None
    if not isinstance(scope,dict) or set(scope)-{'pages','regions','input_type'}:raise ValueError('传输范围结构无效')
    selected=scope.get('pages');regions=scope.get('regions',{});kind=scope.get('input_type','images')
    if not isinstance(selected,list) or not selected or any(type(p) is not int or p not in pages for p in selected) or len(set(selected))!=len(selected):raise ValueError('指定页面无效')
    if kind not in ('images','pdf') or not isinstance(regions,dict):raise ValueError('传输类型无效')
    if any(str(p) not in {str(n) for n in selected} or not valid_box(box) for p,box in regions.items()):raise ValueError('区域范围无效')
    if regions and kind=='pdf':raise ValueError('原生 PDF 不支持局部区域授权，请选择图片')
    return dict(pages=selected,regions={str(p):box for p,box in regions.items()},input_type=kind)

def contained(box,outer):return bool(box and outer and outer[0]<=box[0]<box[2]<=outer[2] and outer[1]<=box[1]<box[3]<=outer[3])

def restrict(result,scope):
    if not scope:return result
    for cell in list(result['fields'].values())+[v for row in result['items'] for v in row.values()]:
        region=scope['regions'].get(str(cell.get('page')))
        if cell.get('page') not in scope['pages'] or region and not contained(cell.get('bbox'),region):
            cell['evidence']=[];cell['status']='source_missing';cell['evidence_issue']='模型位置不属于已授权页面/区域；保留候选，不确认来源'
    return result

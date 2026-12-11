"""Read-only multi-provider comparison; ambiguity remains unassociated."""
from ..ocr.schema import BASIC_FIELDS
from ..ocr.provenance import confirmation_valid
from ..vision.evaluation import box_for
from .presentation import overlap
from decimal import Decimal, InvalidOperation
from datetime import datetime
import re
KEYS=('serial_no','item_code','description','quantity','unit_price','uom','unit','line_amount','vat')

def comparison_value(value,key):
    """Normalize only unambiguous comparison values; never modify the source."""
    if value is None or str(value).strip()=='':return None
    value=str(value).strip()
    if key in ('amount_before_tax','vat_amount','invoice_total','quantity','unit_price','line_amount','vat'):
        if re.fullmatch(r'[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?',value):
            try:return ('decimal',Decimal(value.replace(',','')))
            except InvalidOperation:pass
    if key=='invoice_date':
        for fmt in ('%Y-%m-%d','%d-%b-%Y','%d-%B-%Y','%Y/%m/%d'):
            try:return ('date',datetime.strptime(value,fmt).date())
            except ValueError:pass
        m=re.fullmatch(r'(\d{1,2})[/-](\d{1,2})[/-](\d{4})',value)
        if m and (int(m[1])>12 or int(m[2])>12):
            try:return ('date',datetime(int(m[3]),int(m[2]) if int(m[1])>12 else int(m[1]),int(m[1]) if int(m[1])>12 else int(m[2])).date())
            except ValueError:pass
    return ('literal',value)

def _page(item):
    pages={e.get('page') for cell in item.values() if isinstance(cell,dict) for e in cell.get('evidence',[]) if e.get('page')}
    if len(pages)==1:return next(iter(pages))
    pages={cell.get('page') for cell in item.values() if isinstance(cell,dict) and cell.get('value') is not None and cell.get('page')}
    return next(iter(pages)) if len(pages)==1 else None

def _value(item,key):return (item.get(key) or {}).get('value')

def _candidate(a,b):
    pa,pb=_page(a),_page(b)
    if pa is None or pa!=pb:return None
    if overlap(box_for(a),box_for(b))>=.65:return '同页唯一位置'
    ac,bc=_value(a,'item_code'),_value(b,'item_code')
    if ac and bc and ac==bc and (a.get('item_code') or {}).get('evidence'):
        return '同页唯一票面 Code 候选'
    ad,bd=_value(a,'description'),_value(b,'description')
    if ad and bd and str(ad).strip().casefold()==str(bd).strip().casefold() and (a.get('description') or {}).get('evidence'):
        if all(_value(a,k) is not None and _value(b,k) is not None and comparison_value(_value(a,k),k)==comparison_value(_value(b,k),k) for k in ('quantity','unit_price')):
            return '同页描述、数量及单价候选'
    return None

def match_rows(local,remote):
    """Only reciprocal-unique evidence associations, never ordinal matching."""
    options={(i,j):reason for i,a in enumerate(local) for j,b in enumerate(remote) if (reason:=_candidate(a,b))}
    return {i:(j,reason) for (i,j),reason in options.items()
            if sum(x==i for x,y in options)==1 and sum(y==j for x,y in options)==1}

def rows(document,providers,truth,manual=None):
    manual=manual or {};result=[]
    for provider in providers.values():
        if (str(provider.get('company_id')),provider.get('sha256'))!=(str(document.get('company_id')),document.get('sha256')):raise ValueError('禁止跨公司或 PDF 关联')
    def append(label,key,local,remote,verified,manual_key):
        cells=[local,*[remote.get(p,{}) for p in ('gemini','deepseek')]]
        values=[c.get('value') for c in cells];present=[v for v in values if v is not None]
        normalized={comparison_value(v,key) for v in present}
        if len(normalized)>1:category='conflict';state='差异候选 · 未采用'
        elif len(present)<3:category='missing';state='缺失 / 未运行 · 待核实'
        elif len({str(v) for v in present})>1:category='format_equal';state='格式不同，比较一致 · 待核实'
        else:category='equal';state='一致候选 · 仍需人工核实'
        human=verified.get('value') if confirmation_valid(verified,document) else (str(manual[manual_key])+'（人工修正，未原件确认）' if manual_key in manual else '未逐项确认')
        result.append(dict(label=label,cells=cells,human=human,state=state,category=category,review_required=True))
    for key in BASIC_FIELDS:
        append(key,key,document['fields'].get(key,{}),{p:v['fields'].get(key,{}) for p,v in providers.items()},truth.get('fields',{}).get(key,{}),key)
    matches={};used={p:set() for p in providers}
    for p,v in providers.items():
        for i,(j,reason) in match_rows(document['items'],v['items']).items():matches[p,i]=j;used[p].add(j)
    for i,local in enumerate(document['items']):
        for key in KEYS:
            remote={p:v['items'][matches[p,i]].get(key,{}) for p,v in providers.items() if (p,i) in matches}
            expected=(truth.get('items',[])[i].get('fields',{}).get(key,{}) if i<len(truth.get('items',[])) else {})
            append(f'商品 {i+1} / {key}',key,local.get(key,{}),remote,expected,f'items.{i}.{key}')
    for p,v in providers.items():
        for i,line in enumerate(v['items']):
            if i in used[p]:continue
            for key in KEYS:
                append(f'{p} 未关联商品 {i+1} / {key}',key,{}, {p:line.get(key,{})},{},'__unmatched__')
                result[-1]['state']='位置关联不明确 · 独立候选，不按行号合并'
    return result

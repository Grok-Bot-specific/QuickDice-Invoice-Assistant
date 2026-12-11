"""Seven-field export policy. Derived values never mutate extraction evidence."""
from copy import deepcopy
from decimal import Decimal
import re

UNITS = {'pcs':'PCS','pc':'PCS','ea':'EA','pkt':'PKT','hour':'Hour','hours':'Hour',
         'hr':'Hour','set':'SET','roll':'Roll','ctn':'CTN','pack':'Pack','trip':'Trip',
         'drum':'Drum','month':'Month','kg':'KG','قطعة':'PCS','قطع':'PCS','ساعة':'Hour',
         'ساعات':'Hour','علبة':'Pack','لفة':'Roll'}
def english_text(text):
    import unicodedata
    return all(not c.isalpha() or 'LATIN' in unicodedata.name(c,'') for c in text)

TOKEN = '|'.join(sorted(map(re.escape, UNITS), key=len, reverse=True))

def unit_value(row):
    """Return value, provenance, reason, quantity; dimensions are not units."""
    quantity=row.get('quantity')
    qm=re.fullmatch(r'\s*([0-9]+(?:[.,][0-9]+)?)\s*('+TOKEN+r')\s*',str(quantity or ''),re.I)
    if qm:quantity=qm[1]
    explicit=row.get('original_uom')
    if explicit and str(explicit).strip():
        unit=UNITS.get(str(explicit).strip().casefold(),str(explicit).strip())
        if unit.isascii():return unit,'printed','独立票面单位',quantity
    if qm:return UNITS[qm[2].casefold()],'printed','Quantity 单元格包含单位',quantity
    desc=str(row.get('original_description') or row.get('english_description') or '')
    m=re.search(r'(?:\bUnit\s*[:=]\s*|\bUoM\s*[:=]\s*|\b[0-9]+\s+)('+TOKEN+r')(?!\w)',desc,re.I)
    if m:return UNITS[m[1].casefold()],'printed','Description 包含明确单位',quantity
    # Model inference must carry a rationale; old unlabelled suggestions are ignored.
    if row.get('unit_source')=='inferred' and row.get('unit_reason') and row.get('unit'):
        unit=str(row['unit'])
        if unit.isascii() and not (re.search(r'\d\s*[x×*]\s*\d',desc,re.I) and unit.lower() in ('m','mm','cm')):
            return unit,'inferred',row['unit_reason'],quantity
    if re.search(r'\b(?:bearing|safety shoe|binder clip)\b',desc,re.I):
        return 'PCS','inferred','可逐件计量的商品语义；非票面单位',quantity
    return None,'unknown','无法确定交易计量单位；未将规格尺寸作为单位',quantity

def prepare(payload,candidate):
    result=deepcopy(candidate);warnings=[];details=[]
    items=payload.get('items',[])
    if not items or len(items)!=len(result.get('items',[])):raise ValueError('AI 商品表缺失或行数不一致')
    if payload.get('table_complete') is False:raise ValueError('AI 报告商品表不完整，需定向复查')
    for n,(raw,item) in enumerate(zip(items,result['items']),1):
        unit,unit_source,reason,qty=unit_value(raw)
        code=raw.get('code');status=raw.get('code_status')
        if status not in ('printed','absent','unreadable','unknown'):
            status='printed' if code else 'unknown'
        if status in ('unreadable','unknown') or (status=='printed' and not code):
            raise ValueError(f'第 {n} 行 Code 是否存在或内容无法确定，需定向复查')
        if status=='absent' and code:raise ValueError(f'第 {n} 行 Code 状态冲突')
        desc=raw.get('english_description') or raw.get('original_description')
        if not desc or not english_text(str(desc)):raise ValueError(f'第 {n} 行英文 Description 缺失')
        price=raw.get('unit_price')
        amount=raw.get('line_amount')
        # Whole-period service lines have an amount but no quantity or unit price.
        if (qty in (None,'')) and (price in (None,'')) and (amount not in (None,'')):
            qty=1;price=amount
        for value,label,positive in ((qty,'Quantity',True),(price,'Unit Price',False)):
            try:
                val=Decimal(str(value).replace(',',''))
                if not val.is_finite() or val<0 or (positive and val==0):raise ValueError()
            except Exception:raise ValueError(f'第 {n} 行 {label} 无法提取') from None
        page=raw.get('source_page')
        if type(page) is not int or page not in candidate.get('selected_pages',[]):raise ValueError(f'第 {n} 行缺少来源页')
        for key,value in (('item_code',code),('description',desc),('quantity',qty),('unit_price',price),('uom',unit)):
            item.setdefault(key,{})['value']=value
        item['uom']['source']=unit_source;item['uom']['reason']=reason
        item['item_code']['source']=status
        details.append(dict(row=n,code=code,code_source=status,unit=unit,unit_source=unit_source,unit_reason=reason,page=page,description=desc,quantity=qty,unit_price=price))
        if not unit:warnings.append(f'第 {n} 行 Unit 留空：{reason}')
        elif unit_source=='inferred':warnings.append(f'第 {n} 行 Unit={unit} 为语义推断')
        if status=='absent':warnings.append(f'第 {n} 行票面无 Code；无适用规则时 B 留空，ERP 接受性尚未实测')
    return result,warnings,details

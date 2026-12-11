"""Accuracy requires explicit field/line ground-truth confirmation, not OCR confidence."""
from decimal import Decimal
import re
from .extraction import normalize

MONEY={'amount_before_tax','vat_amount','invoice_total','quantity','unit_price','line_amount','vat'}


def comparable(value,key):
    if value is None:return None
    value=normalize(str(value)).strip()
    if key in MONEY:
        try:return Decimal(value.replace(',',''))
        except Exception:return value
    return re.sub(r'\s+',' ',value).casefold()


def evaluate(predicted,truth):
    if truth.get('sha256')!=predicted['sha256']:raise ValueError('标准答案 PDF 哈希不匹配')
    if truth.get('confirmed') is not True or not truth.get('reviewer'):
        raise ValueError('标准答案尚未由审核人确认，禁止计算准确率')
    details=[]
    from .provenance import confirmation_valid
    for key,label in truth['fields'].items():
        if not confirmation_valid(label,predicted):raise ValueError('字段尚未完成原件与来源确认：'+key)
        actual=predicted['fields'].get(key,{}).get('value')
        expected=label['value']
        details.append(dict(field=key,expected=expected,predicted=actual,correct=comparable(actual,key)==comparable(expected,key)))
    if truth.get('items_confirmed') is not True:raise ValueError('商品行标准答案尚未确认')
    expected_items=truth.get('items',[])
    actual_items=predicted.get('items',[])
    for item in expected_items:
        if not all(isinstance(cell,dict) and confirmation_valid(cell,predicted) for cell in item.values()):
            raise ValueError('商品标准答案缺少逐格原件来源确认')
    line_details=[]
    for row in range(max(len(expected_items),len(actual_items))):
        if row>=len(expected_items) or row>=len(actual_items):
            line_details.append(dict(row=row+1,correct=False,reason='missing/extra line'));continue
        correct=all(comparable(actual_items[row].get(k,{}).get('value'),k)==comparable(v.get('value'),k) for k,v in expected_items[row].items())
        line_details.append(dict(row=row+1,correct=correct))
    return dict(field_accuracy=sum(d['correct'] for d in details)/len(details) if details else None,
        exact_line_accuracy=sum(d['correct'] for d in line_details)/len(line_details) if line_details else None,
        expected_line_count=len(expected_items),predicted_line_count=len(actual_items),fields=details,lines=line_details)

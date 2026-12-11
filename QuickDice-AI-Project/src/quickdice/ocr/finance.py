"""Evidence-based arithmetic diagnostics. Calculated values NEVER overwrite OCR fields."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from dataclasses import asdict

CENT=Decimal('0.01')


def number(value):
    if value is None:return None
    try:
        result=Decimal(value.replace(',',''))
        return result if result.is_finite() else None
    except (InvalidOperation,AttributeError):return None


def validate(invoice, warning_threshold='0.00'):
    threshold=number(str(warning_threshold))
    if threshold is None or not threshold.is_finite() or threshold<0:raise ValueError('差异提示阈值必须为非负金额')
    checks=[]
    def check(code,label,observed,expected,evidence=None,tolerance=Decimal('0')):
        a,b=number(observed),number(expected) if isinstance(expected,str) else expected
        status='unresolved' if a is None or b is None else 'consistent' if a==b else 'suspicious'
        checks.append(dict(code=code,label=label,status=status,observed=observed,
            calculated=str(b) if b is not None else None,source='calculation_reference',read_only=True,confirmed=False,
            severity='unresolved' if a is None or b is None else 'warning' if abs(a-b)>threshold else 'information',
            difference=str(a-b) if a is not None and b is not None else None,
            evidence=[asdict(t) for t in (evidence or [])],tolerance=str(tolerance),requires_review=True))
    def get(item,key):return item[key].value if key in item else None
    for i,item in enumerate(invoice.items):
        qty=number(get(item,'quantity'));price=number(get(item,'unit_price'));discount=number(get(item,'discount'))
        net_price=number(get(item,'discounted_unit_price'))
        observed=get(item,'line_amount')
        evidence=[t for key in ('quantity','unit_price','discount','line_amount') if key in item for t in item[key].evidence]
        if qty is not None and price is not None:
            expected=qty*(net_price if net_price is not None else price)
            if discount is not None and net_price is None:expected-=discount
            # No discount printed is not a claim that discounts cannot exist; flag context.
            check(f'line.{i}.net','Quantity × Unit Price，扣除明确提供的折扣',observed,expected,evidence)
        else:check(f'line.{i}.net','数量或单价缺失',observed,None,evidence)
        rate=number(get(item,'vat_rate'));net=number(observed);vat=number(get(item,'vat'))
        if rate is not None and net is not None:
            check(f'line.{i}.vat','票面税率 × 税前行金额',get(item,'vat'),(net*rate/100).quantize(CENT,rounding=ROUND_HALF_UP),item['vat'].evidence)
        elif vat is None:
            check(f'line.{i}.vat','税额/税率未可靠识别，不视为零税率',get(item,'vat'),None,item['vat'].evidence)
        if net is not None and vat is not None:
            check(f'line.{i}.gross','税前行金额 + VAT',get(item,'gross_amount'),net+vat,item['gross_amount'].evidence)
    fields=invoice.fields
    net=number(fields['amount_before_tax'].value);vat=number(fields['vat_amount'].value)
    adjustment=number(fields.get('rounding_adjustment').value) if fields.get('rounding_adjustment') else None
    if net is not None and vat is not None:
        check('invoice.total','税前总额 + VAT + 明确舍入差额',fields['invoice_total'].value,net+vat+(adjustment if adjustment is not None else 0),fields['invoice_total'].evidence)
    else:check('invoice.total','税前总额 / VAT 缺失',fields['invoice_total'].value,None,fields['invoice_total'].evidence)
    nets=[number(get(item,'line_amount')) for item in invoice.items]
    vats=[number(get(item,'vat')) for item in invoice.items]
    check('invoice.line_net_sum','商品税前行金额合计',fields['amount_before_tax'].value,sum(nets,Decimal(0)) if nets and all(v is not None for v in nets) else None,fields['amount_before_tax'].evidence)
    check('invoice.line_vat_sum','商品 VAT 合计',fields['vat_amount'].value,sum(vats,Decimal(0)) if vats and all(v is not None for v in vats) else None,fields['vat_amount'].evidence)
    rounded=[];references=[]
    for i,item in enumerate(invoice.items):
        line_net=number(get(item,'line_amount'));rate=number(get(item,'vat_rate'))
        calculated=(line_net*rate/100).quantize(CENT,rounding=ROUND_HALF_UP) if line_net is not None and rate is not None else None
        rounded.append(calculated)
        references.append(dict(row=i+1,printed_net=get(item,'line_amount'),printed_rate=get(item,'vat_rate'),
            printed_vat=get(item,'vat'),calculated=str(calculated) if calculated is not None else None,
            evidence=[asdict(t) for key in ('line_amount','vat_rate','vat') if key in item for t in item[key].evidence]))
    check('invoice.rounded_line_vat_sum','逐行按票面税率舍入的 VAT 参考合计（不调整票面税额）',fields['vat_amount'].value,
        sum(rounded,Decimal(0)) if rounded and all(v is not None for v in rounded) else None,fields['vat_amount'].evidence)
    checks[-1]['line_references']=references
    before=number(fields.get('amount_before_discount').value) if fields.get('amount_before_discount') else None
    discount=number(fields.get('discount_amount').value) if fields.get('discount_amount') else None
    if before is not None and discount is not None:
        check('invoice.discount','明确折扣前金额 - 总折扣',fields['amount_before_tax'].value,before-discount,fields['amount_before_tax'].evidence)
    if fields.get('balance_due') and fields['balance_due'].value is not None:
        check('invoice.balance','Balance Due 与含税总额（仅候选核对，不覆盖）',fields['balance_due'].value,fields['invoice_total'].value,fields['balance_due'].evidence)
    currency=fields['currency'].value
    checks.append(dict(code='currency',label='货币必须有票面证据',status='consistent' if currency else 'unresolved',observed=currency,requires_review=True))
    for key in ('invoice_total','vat_amount','amount_before_tax','balance_due'):
        if key not in fields:continue
        value=number(fields[key].value)
        if value is not None and currency in ('SAR','USD','EUR','AED','GBP') and value.as_tuple().exponent < -2:
            checks.append(dict(code='precision.'+key,label='货币金额小数位异常，可能与噪声粘连；未推算覆盖',status='suspicious',observed=fields[key].value,
                evidence=[asdict(t) for t in fields[key].evidence],requires_review=True))
    for table in invoice.tables:
        checks.append(dict(code=f'table.{table["page"]}.rows',label='数字行锚点与完整商品候选数量',
            status='consistent' if table.get('candidate_rows')==table.get('extracted_rows') else 'suspicious',
            observed=table.get('extracted_rows'),detected_candidates=table.get('candidate_rows'),requires_review=True,
            note='结构一致不代表识别准确或整张发票可用'))
    for diagnostic in checks:
        diagnostic.update(read_only=True,confirmed=False,warning_threshold=str(threshold))
    invoice.checks=checks
    return checks


def diagnostic_snapshot(document,warning_threshold='0.00'):
    """Recompute a detached view, including older results; never write input artifacts."""
    from dataclasses import fields
    from .schema import Invoice,Value,Token,BASIC_FIELDS,ITEM_FIELDS
    keys={f.name for f in fields(Value)}
    def hydrate(value):return Value(**{k:v for k,v in value.items() if k in keys and k!='evidence'},evidence=[Token(**t) for t in value.get('evidence',[])])
    invoice=Invoice(document.get('source_pdf',''),document['sha256'],str(document.get('company_id','')),[])
    invoice.fields={k:Value() for k in BASIC_FIELDS}
    invoice.fields.update({k:hydrate(v) for k,v in document.get('fields',{}).items()})
    invoice.items=[{k:hydrate(row.get(k,{})) for k in ITEM_FIELDS} for row in document.get('items',[])]
    invoice.tables=document.get('tables',[])
    return validate(invoice,warning_threshold)

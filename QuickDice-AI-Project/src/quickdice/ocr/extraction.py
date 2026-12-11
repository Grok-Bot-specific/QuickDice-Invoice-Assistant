"""Template-independent layout proposals. Every proposal remains subject to review.

No vendor-specific answers, inferred VAT rates, default amounts or filename overrides.
"""
import re
from dataclasses import asdict
from datetime import date
from decimal import Decimal, InvalidOperation
from .schema import BASIC_FIELDS, SUPPLIER_FIELDS, ITEM_FIELDS, Invoice, Token, Value

TRANSLATION = str.maketrans('٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫٬', '01234567890123456789.,')


def normalize(text):
    return text.translate(TRANSLATION).replace('\u200f','').replace('\u200e','')


def decimal_value(text):
    text=normalize(text).strip()
    if not re.fullmatch(r'-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?',text):
        return None
    try:
        return format(Decimal(text.replace(',','')), 'f')
    except InvalidOperation:
        return None


def date_candidates(text):
    text=normalize(text)
    candidates=[]
    months={m:i+1 for i,m in enumerate(('jan','feb','mar','apr','may','jun','jul','aug','sep','oct','nov','dec'))}
    for match in re.finditer(r'\b(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\b|\b(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})\b|\b(\d{1,2})[- /](Jan\w*|Feb\w*|Mar\w*|Apr\w*|May|Jun\w*|Jul\w*|Aug\w*|Sep\w*|Oct\w*|Nov\w*|Dec\w*)[- /](\d{4})\b',text,re.I):
        g=match.groups()
        if g[0]:
            triples=[tuple(map(int,g[:3]))]
        elif g[3]:
            d,m,y=map(int,g[3:6]); triples=[(y,m,d)]
            if d!=m and d<=12 and m<=12: triples.append((y,d,m))
        else:
            triples=[(int(g[8]),months[g[7][:3].lower()],int(g[6]))]
        for triple in triples:
            try: candidates.append(date(*triple).isoformat())
            except ValueError: pass
    return list(dict.fromkeys(candidates))


def rows(tokens):
    result=[]
    for token in sorted(tokens,key=lambda t:(t.page,(t.box[1]+t.box[3])/2,t.box[0])):
        center=(token.box[1]+token.box[3])/2
        height=token.box[3]-token.box[1]
        if result and token.page==result[-1][1][0].page and abs(center-result[-1][0]) < max(.0035,min(height,.018)*.55):
            result[-1][1].append(token)
        else:
            result.append((center,[token]))
    return [sorted(ts,key=lambda t:t.box[0]) for _,ts in result]


def joined(ts):
    return ' '.join(normalize(t.text) for t in ts)


LABELS = {
    'supplier_invoice_no': r'\b(?:invoice\s*(?:no\.?|number)|invoice\s*#)|رقم\s*الفاتورة',
    'invoice_date': r'\b(?:invoice\s*(?:issue\s*)?date|issue\s*date)\b|تاريخ\s*(?:إصدار\s*)?الفاتورة',
    'amount_before_tax':r'(?:total\s*(?:taxable\s*)?(?:amount\s*)?(?:excluding\s*(?:vat|tax)|without\s*(?:vat|tax))|taxable\s*amount|total\s*subject\s*to\s*vat)|الإجمالي\s*الخاضع',
    'vat_amount':r'(?:total\s*vat|vat\s*(?:amount|total)|tax\s*amount|total\s*of\s*vat)|مجموع\s*ضريبة',
    'invoice_total':r'(?:total\s*amount\s*due|net\s*amount\s*incl|balance\s*due|total\s*due\s*amount|invoice\s*total|grand\s*total)|إجمالي\s*المبلغ\s*المستحق',
}
LABELS['amount_before_tax'] += r'|total\s*(?:excl\.?\s*vat|taxable\s*a?mount\s*\(?\s*excludin(?:g)?\s*vat)'
LABELS['amount_before_tax'] += r'|الإجمالي\s*غير\s*شامل[ة]?\s*ضريبة\s*القيمة\s*المضافة'
LABELS['invoice_total'] += r'|net\s*(?:amt|amount)\s*\(?\s*incl\.?\s*vat'
LABELS['invoice_total'] += r'|amount\s*inc\.?\s*vat'
LABELS.update({
    'amount_before_discount':r'gross\s*total',
    'discount_amount':r'total\s*discount',
    'rounding_adjustment':r'round\s*off|rounding\s*(?:difference|adjustment)',
    'balance_due':r'balance\s*due',
    'document_number':r'document\s*(?:number|no\.?)',
    'purchase_order_number':r'\b(?:p\.?o\.?|purchase\s*order)\s*(?:number|no\.?)',
})


def proposals(key, tokens):
    from dataclasses import replace
    def spans(row):
        offset=0;result=[]
        for token in row:
            text=normalize(token.text)
            result.append((offset,offset+len(text),token));offset+=len(text)+1
        return result
    def read(text):
        if key=='invoice_date':
            pattern=r'\b(?:\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}[-/.]\d{1,2}[-/.]\d{4}|\d{1,2}[- /][A-Za-z]+[- /]\d{4})\b'
        elif key in ('supplier_invoice_no','document_number','purchase_order_number'):
            pattern=r'(?<!\w)(?:[A-Z]{1,6}[-./]?)?\d[\w./-]*(?!\w)'
        else:pattern=r'(?<![\w.])-?\d[\d,]*(?:\.\d{1,4})?(?![\w.%])'
        for m in re.finditer(pattern,text,re.I):
            raw=m.group()
            if key=='invoice_date':values=date_candidates(raw)
            elif key in ('supplier_invoice_no','document_number','purchase_order_number'):
                values=[raw] if len(raw)<=40 and not date_candidates(raw) else []
            else:values=[decimal_value(raw)]
            for value in values:
                if value is not None:yield value,m.start(),m.end()
    def located(row,start,end):
        result=[]
        for a,b,t in spans(row):
            if a<end and b>start:
                snippet=normalize(t.text)[max(0,start-a):min(b-a,end-a)]
                # The OCR box remains exact; a partial-token snippet has no invented box.
                result.append(replace(t,text=snippet,raw_text=t.raw_text or t.text,
                    operation='field_value_span' if snippet!=normalize(t.text) else t.operation))
        return result
    found=[]
    for row in rows(tokens):
        line=joined(row)
        match=re.search(LABELS[key],line,re.I)
        if not match: continue
        if key in ('amount_before_tax','vat_amount','invoice_total'):
            header_terms=sum(bool(re.search(pattern,line,re.I)) for pattern in (r'\bqty\b|quantity',r'unit\s*(?:rate|price)',r'description|nature\s*of',r'\bdiscount\b'))
            if header_terms>=2:continue
        tail=line[match.end():]
        values=list(read(tail))
        for value,start,end in values:
            found.append((value,located(row,match.end()+start,match.end()+end)))
        # Adjacent below label (same x region), never an arbitrary first number.
        if not values:
            labels=[t for a,b,t in spans(row) if a<match.end() and b>match.start()]
            label_bottom=max(t.box[3] for t in labels)
            x0=min(t.box[0] for t in labels); x1=max(t.box[2] for t in labels)
            near=[t for t in tokens if t.page==row[0].page and label_bottom < t.box[1] < label_bottom+.035 and x0-.02 < (t.box[0]+t.box[2])/2 < x1+.02]
            near=sorted(near,key=lambda t:t.box[0])
            below=joined(sorted(near,key=lambda t:t.box[0]))
            for value,start,end in read(below):found.append((value,located(near,start,end)))
    return found


def evidence_projection(document):
    """Repair older UI evidence on a detached view; never change an extracted value.

    Older JSON and raw page OCR stay intact. Binding history makes a source-only
    correction distinguishable from a financial/manual value correction.
    """
    from copy import deepcopy
    view=deepcopy(document)
    tokens=[Token(**t) for p in view.get('pages',[]) for t in (p.get('tokens') or p.get('embedded',[]))]
    for key,field in view.get('fields',{}).items():
        if key not in LABELS or field.get('source') not in ('structured','ocr','ocr_retry'):continue
        evidence=field.get('evidence',[])
        matches=proposals(key,tokens) or proposals(key,[Token(**t) for t in evidence])
        selected=next((ts for value,ts in matches if value==field.get('value')),None)
        if selected:
            new=[asdict(t) for t in selected]
            if new!=evidence:
                field.setdefault('evidence_binding_history',[]).append(dict(evidence=evidence,reason='value-specific source projection; no value change'))
                field['evidence']=new
    return view


def extract_items(pages):
    items=[]
    # Header meanings -> learned positions. Works left/right order; no fixed coordinates.
    patterns={'description':r'nature\s*of|description|البيان|السلع', 'quantity':r'^qty$|quantity|^الكمية$',
              'unit_price':r'unit\s*(?:price|rate)|^u\.?p\.?r\.?$|سعر\s*الوحدة',
              'line_amount':r'taxable\s*(?:amount|amt)|total\s*(?:after|price)|^amount$|القيمة\s*الخاضعة',
              'uom':r'^uom$|^unit$|^وحدة$','vat':r'tax\s*amount|vat\s*amount',
              '__discount':r'^disc(?:ount)?$', '__rate':r'^vat$|^tax\s*rate$|^rate$',
              '__sku':r'code\s*\(sku\)|^item\s*(?:no|code)|^product\s*code$',
              '__serial':r'^#$|^s[l1i]\.?\s*no\.?$|^serial\s*no',
              '__gross':r'^total\s*amount$|^item\s*sub\s*total$|^sub\s*total$'}
    inherited=None
    for page in pages:
        tokens=page.tokens or page.embedded
        line_rows=rows(tokens)
        headers={}
        header_bottom=0
        for row in line_rows:
            if not any(re.search(patterns['description'],t.text,re.I) for t in row): continue
            anchor=min(t.box[1] for t in row)
            neighborhood=[t for t in tokens if anchor-.025<t.box[1]<anchor+.055]
            for field,pattern in patterns.items():
                options=[t for t in neighborhood if re.search(pattern,normalize(t.text),re.I)]
                if options:
                    best=options[0]
                    headers[field]=(best.box[0]+best.box[2])/2
                    header_bottom=max(header_bottom,best.box[3])
            if len([k for k in headers if not k.startswith('__')])>=3 and 'description' in headers and 'quantity' in headers: break
            headers={}
        if not headers:
            # Continuation only when a matching descriptive header exists on that page.
            continue
        columns=sorted(headers,key=headers.get)
        for row in line_rows:
            if min(t.box[1] for t in row)<header_bottom+.002: continue
            if re.search(r'total\s*(?:amount|qty|quantity|vat)|grand\s*total|bank\s*details|amount\s*in\s*words',joined(row),re.I): break
            cells={key:[] for key in headers}
            for t in row:
                closest=min(columns,key=lambda key:abs((t.box[0]+t.box[2])/2-headers[key]))
                cells[closest].append(t)
            desc=joined(cells.get('description',[])).strip()
            nums={key:decimal_value(joined(cells.get(key,[]))) for key in ('quantity','unit_price','line_amount','vat')}
            qty_text=joined(cells.get('quantity',[]))
            qty_uom=re.fullmatch(r'\s*(\d+(?:\.\d+)?)\s+([A-Za-z]+)\s*',qty_text)
            if qty_uom: nums['quantity']=decimal_value(qty_uom[1])
            if desc and any(c.isalpha() for c in desc) and nums.get('quantity') is not None and nums.get('unit_price') is not None:
                item={key:Value() for key in ITEM_FIELDS}
                item['description']=Value(desc,evidence=cells['description'])
                for key,value in nums.items(): item[key]=Value(value,evidence=cells.get(key,[]))
                if cells.get('uom'): item['uom']=Value(joined(cells['uom']),evidence=cells['uom'])
                elif qty_uom:item['uom']=Value(qty_uom[2],evidence=cells['quantity'])
                item['classification_basis'].issues=['Phase 2B 分类尚未启用']
                items.append(item)
            elif desc and items and not any(nums.values()) and min(t.box[1] for t in row)-max(t.box[3] for t in items[-1]['description'].evidence)<.025:
                items[-1]['description'].value+=' '+desc
                items[-1]['description'].evidence.extend(cells['description'])
    return items


def supplier_region(pages):
    """Use explicit party sections and repeated field labels, not vendor coordinates."""
    for page in pages:
        tokens=page.tokens or page.embedded
        sellers=[t for t in tokens if re.fullmatch(r'\s*(?:our\s*details|supplier(?:\s*details)?|seller)\s*[:：]?\s*',t.text,re.I)]
        buyers=[t for t in tokens if re.fullmatch(r'\s*(?:client\s*details|customer(?:\s*details)?|buyer)\s*[:：]?\s*',t.text,re.I)]
        if not sellers or not buyers:continue
        seller=sellers[0];buyer=buyers[0]
        if buyer.box[1]>seller.box[3]+.02:
            return [t for t in tokens if seller.box[3]<t.box[1]<buyer.box[1]],'explicit vertical supplier/client sections'
        if abs(seller.box[1]-buyer.box[1])<.025:
            boundaries=[]
            for row in rows(tokens):
                labels=[t for t in row if re.fullmatch(r'\s*(?:name|vat\s*(?:no\.?|number)|building\s*(?:no\.?|number))\s*[:：]?\s*',t.text,re.I)]
                if len(labels)==2 and labels[0].box[1]>seller.box[3]:boundaries.append(labels[1].box[0])
            if not boundaries:continue
            boundary=sorted(boundaries)[len(boundaries)//2]
            below=[t for t in tokens if t.box[1]>max(seller.box[3],buyer.box[3])]
            ends=[t.box[1] for t in below if re.search(r'line\s*items|nature\s*of\s*goods|product\s*code\s*&?\s*description',t.text,re.I)]
            end=min(ends) if ends else 1
            left=seller.box[0]<buyer.box[0]
            return [t for t in below if t.box[1]<end and ((t.box[0]+t.box[2])/2<boundary if left else (t.box[0]+t.box[2])/2>=boundary)],'explicit side-by-side seller/buyer sections'
    return [],'unresolved supplier region'


def extract_supplier(invoice):
    region,basis=supplier_region(invoice.pages)
    if not region:return
    labels={
        'supplier_name':r'^Name\s*[:：]?', 'street_name':r'^Street\s*(?:Name)?\s*[:：]?',
        'building_number':r'\bBuilding\s*(?:No\.?|Number)\s*[:：]?',
        'additional_number':r'\b(?:Addl\.?\s*No\.?|Additional\s*(?:No\.?|Number))\s*[:：]?',
        'postal_code':r'\b(?:ZIP[/ ]*)?Postal\s*Code\s*[:：]?',
        'client_city':r'\bCity\s*[:：]?', 'district_neighborhood':r'\bDistrict\s*[:：]?',
        'supplier_other_id':r'\b(?:CRN|Other\s*Seller\s*ID)\s*[:：]?',
    }
    all_labels=re.compile(r'\b(?:Name|Street\s*Name|Building\s*(?:No\.?|Number)|City|District|Postal\s*Code|Country|CRN|Addl\.?\s*No\.?)\s*[:：]',re.I)
    for key,pattern in labels.items():
        candidates=[]
        for row in rows(region):
            line=joined(row)
            match=re.search(pattern,line,re.I)
            if not match:continue
            tail=line[match.end():].strip(' :|')
            next_label=all_labels.search(tail)
            if next_label:tail=tail[:next_label.start()].strip(' :|')
            if key in ('building_number','additional_number','postal_code'):
                numbers=re.findall(r'\b\d{3,6}\b',tail)
                tail=numbers[0] if len(set(numbers))==1 else ''
            if not tail:
                label_x=max(t.box[2] for t in row)
                label_bottom=max(t.box[3] for t in row)
                next_rows=[t for t in region if label_bottom<t.box[1]<label_bottom+.045 and t.box[0]>=min(x.box[0] for x in row)-.02]
                if key=='supplier_name' and next_rows:
                    candidate_rows=rows(next_rows)
                    next_line=candidate_rows[0]
                    if not all_labels.search(joined(next_line)):tail=joined(next_line);row+=next_line
            if tail:candidates.append((tail,row))
        if candidates:
            value,evidence=candidates[0]
            invoice.fields[key]=Value(value,evidence=evidence,candidates=list(dict.fromkeys(v for v,_ in candidates)),issues=[basis+'; 待人工核实'])
    vats=[t for t in region if re.search(r'(?<!\d)3\d{13}3(?!\d)',normalize(t.text))]
    numbers=list(dict.fromkeys(re.search(r'3\d{13}3',normalize(t.text)).group() for t in vats))
    if len(numbers)==1:
        invoice.fields['supplier_vat_number']=Value(numbers[0],evidence=vats,candidates=numbers,issues=[basis+'; 待人工核实'])
    address_keys=('street_name','building_number','additional_number','postal_code','client_city','district_neighborhood')
    parts=[invoice.fields[k].value for k in address_keys if invoice.fields[k].value]
    if parts:
        invoice.fields['supplier_address']=Value(', '.join(parts),evidence=[t for k in address_keys for t in invoice.fields[k].evidence],issues=['按明确的供应商区域整理；未使用本地资料补充，待人工核实'])


def extract_invoice(source_pdf, filehash, company, pages, filename_rule=None):
    invoice=Invoice(str(source_pdf),filehash,str(company),pages)
    invoice.fields={key:Value() for key in BASIC_FIELDS+SUPPLIER_FIELDS+tuple(LABELS)}
    tokens=[t for p in pages for t in (p.tokens or p.embedded)]
    # Spatially join split field LABELS, preserving their provenance.
    for first in list(tokens):
        if re.search(r'^invoice\s*issue$',first.text.strip(),re.I):
            second=next((t for t in tokens if re.fullmatch('date',t.text.strip(),re.I) and t.page==first.page and
                abs(t.box[1]-first.box[3])<.025 and t.box[0]<first.box[2] and t.box[2]>first.box[0]),None)
            if second:
                tokens.append(Token('Invoice Issue Date',[min(first.box[0],second.box[0]),min(first.box[1],second.box[1]),max(first.box[2],second.box[2]),max(first.box[3],second.box[3])],
                    first.confidence,first.provider,first.page,first.text+' / '+second.text,'spatial_label_join'))
    for key in LABELS:
        candidates=proposals(key,tokens)
        unique=list(dict.fromkeys(v for v,_ in candidates))
        if unique:
            value,evidence=candidates[0]
            invoice.fields[key]=Value(value,evidence=evidence,candidates=unique,
                issues=['存在多个候选，请核对原件'] if len(unique)>1 else ['待人工核实；引擎置信度不代表准确率'])
            invoice.fields[key].candidate_records=[dict(value=v,source='structured_ocr',evidence=[asdict(t) for t in ts],confirmed=False) for v,ts in candidates]
            if key in ('amount_before_tax','vat_amount','invoice_total') and '.' in value and len(value.split('.')[1])>2:
                invoice.fields[key].issues.append('金额候选超过2位小数，可能 OCR 尾部粘连；未自动舍入')
    vat_tokens=[t for t in tokens if re.search(r'(?<!\d)3\d{13}3(?!\d)', normalize(t.text))]
    vats=list(dict.fromkeys(re.search(r'3\d{13}3',normalize(t.text)).group() for t in vat_tokens))
    # Supplier/customer VAT coexist on most real invoices. Never choose first automatically.
    if vats:
            invoice.fields['supplier_vat_number']=Value(None,evidence=vat_tokens,
            candidates=vats,issues=['必须区分 Supplier 和 Buyer VAT；禁止按首个税号自动通过'])
    currencies=[t for t in tokens if re.search(r'\b(?:SAR|USD|EUR|AED|GBP)\b',t.text,re.I)]
    codes=list(dict.fromkeys(re.search(r'\b(SAR|USD|EUR|AED|GBP)\b',t.text,re.I).group().upper() for t in currencies))
    if codes: invoice.fields['currency']=Value(codes[0] if len(codes)==1 else None,evidence=currencies,candidates=codes)
    # Names/addresses are candidate regions only, not guessed verified field values.
    name_tokens=[t for t in tokens if t.page==1 and t.box[1]<.18 and any(c.isalpha() for c in t.text)]
    invoice.fields['supplier_name'].evidence=name_tokens
    invoice.fields['supplier_name'].issues=['页首候选区域；供应商名称与地址需人工确认']
    company_rows=[row for row in rows(name_tokens) if re.search(r'\b(?:company|limited|ltd\.?|trading|establishment|est\.?)\b',joined(row),re.I)]
    if company_rows:
        names=list(dict.fromkeys(joined(row) for row in company_rows))
        invoice.fields['supplier_name']=Value(names[0],evidence=company_rows[0],candidates=names,issues=['页首企业名称候选，需对照原件核实'])
    extract_supplier(invoice)
    from .parties import separate_parties
    separate_parties(invoice)
    from pathlib import Path
    stem=normalize(Path(source_pdf).stem)
    regex=filename_rule or r'^(?P<number>.+?)\s+(?P<date>\d{4}-\d{1,2}-\d{1,2})$'
    if len(regex)>300: raise ValueError('文件名规则过长')
    match=re.search(regex,stem)
    if match:
        groups=match.groupdict()
        invoice.filename_candidates={'number':groups.get('number','').lstrip('#'), 'dates':date_candidates(groups.get('date',''))}
        recognized=invoice.fields['supplier_invoice_no'].value
        if recognized and re.sub(r'[^\w]','',recognized).casefold()!=re.sub(r'[^\w]','',invoice.filename_candidates['number']).casefold():
            invoice.issues.append('文件名与 PDF 发票号候选不一致')
        original=invoice.fields['invoice_date'].value
        if original and original not in invoice.filename_candidates['dates']:
            invoice.issues.append('文件名日期与 PDF 日期候选不一致')
    from .tables import extract_tables
    invoice.tables, invoice.items=extract_tables(pages)
    if not invoice.tables:
        invoice.items=extract_items(pages)
    invoice.extractor='geometry-layout-v2 (local OCR, experimental; no LLM configured)'
    invoice.schema_version='2A.1.1'
    if not invoice.items: invoice.issues.append('商品表格未可靠提取；禁止生成正式 Excel')
    for key in BASIC_FIELDS:
        if invoice.fields[key].value is None: invoice.issues.append(f'关键字段缺失或不确定：{key}')
    invoice.issues.append('Phase 2A.1 候选全部待核实；仅本地算术诊断，未执行 Phase 2B 业务匹配或正式录入')
    from .finance import validate
    validate(invoice)
    return invoice

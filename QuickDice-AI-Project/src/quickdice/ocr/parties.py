"""Party separation through explicit sections and document hierarchy, never first VAT wins."""
import re
from .schema import Value


def _vat(tokens):
    from .extraction import normalize
    found=[]
    for token in tokens:
        for match in re.finditer(r'(?<!\d)3\d{13}3(?!\d)',normalize(token.text)):
            found.append((match[0],token))
    return found


def _set_vat(invoice,key,tokens,basis):
    candidates=_vat(tokens)
    values=list(dict.fromkeys(value for value,_ in candidates))
    invoice.fields[key]=Value(values[0] if len(values)==1 else None,evidence=[t for _,t in candidates],candidates=values,
        issues=[basis+'；待核实']+(['同一角色区域有多个税号，未自动选择'] if len(values)>1 else []))


def separate_parties(invoice):
    from .extraction import supplier_region,rows,joined,normalize
    supplier,basis=supplier_region(invoice.pages)
    buyer=[]
    for page in invoice.pages:
        tokens=page.tokens or page.embedded
        buyer_labels=[t for t in tokens if re.fullmatch(r'\s*(?:buyer|client\s*details|customer(?:\s*(?:details|name))?)\s*[:：]?\s*',t.text,re.I)]
        seller_labels=[t for t in tokens if re.fullmatch(r'\s*(?:seller|supplier(?:\s*details)?|our\s*details)\s*[:：]?\s*',t.text,re.I)]
        if not buyer_labels:continue
        label=buyer_labels[0]
        ends=[t.box[1] for t in tokens if t.box[1]>label.box[3] and re.search(r'line\s*items|nature\s*of\s*goods|product\s*code.*description|^invoice\s*date$',t.text,re.I)]
        bottom=min(ends) if ends else 1
        if seller_labels and abs(seller_labels[0].box[1]-label.box[1])<.03:
            boundaries=[]
            for row in rows(tokens):
                fields=[t for t in row if re.fullmatch(r'\s*(?:name|vat\s*(?:number|no\.?)|building\s*(?:number|no\.?))\s*[:：]?\s*',t.text,re.I)]
                if len(fields)==2 and fields[0].box[1]>label.box[3]:boundaries.append(fields[1].box[0])
            if boundaries:
                boundary=sorted(boundaries)[len(boundaries)//2]
                buyer_right=label.box[0]>seller_labels[0].box[0]
                buyer=[t for t in tokens if label.box[3]<t.box[1]<bottom and (((t.box[0]+t.box[2])/2>=boundary) if buyer_right else ((t.box[0]+t.box[2])/2<boundary))]
        else:
            start=label.box[3] if re.fullmatch(r'client\s*details\s*[:：]?',label.text.strip(),re.I) else label.box[1]-.022
            buyer=[t for t in tokens if start<t.box[1]<bottom]
            if not supplier:
                supplier=[t for t in tokens if t.box[1]<label.box[1]-.004]
                basis='企业抬头位于明确 Customer 区之前'
        if buyer:break
    if supplier:
        _set_vat(invoice,'supplier_vat_number',supplier,basis)
        # Prefer a full enterprise token over concatenating unrelated bilingual/logo rows.
        entities=[t for t in supplier if re.search(r'\b(?:company|limited|ltd\.?|establishment|est\.?|trading)\b',t.text,re.I)
                  and len(re.findall(r'[A-Za-z]+',t.text))>=2]
        if entities:
            english=[t for t in entities if re.search(r'[A-Za-z]',t.text)]
            chosen=max(english or entities,key=lambda t:len(re.findall(r'[A-Za-z]+',t.text)))
            value=re.sub(r'^Name\s*[:：]\s*','',normalize(chosen.text).strip(),flags=re.I)
            invoice.fields['supplier_name']=Value(value,evidence=[chosen],candidates=list(dict.fromkeys(t.text for t in entities)),issues=[basis+'；企业名称候选，待核实'])
        else:
            # Name values may sit above/below their label in a single multi-line cell.
            labels=[t for t in supplier if re.fullmatch(r'name\s*[:：]?',t.text,re.I)]
            if labels:
                label=labels[0]
                next_fields=[t.box[1] for t in supplier if t.box[1]>label.box[3] and re.search(r'building|street|postal|district',t.text,re.I)]
                end=min(next_fields) if next_fields else label.box[3]+.05
                values=[t for t in supplier if label.box[1]-.025<t.box[1]<end and t.box[0]>label.box[2]+.01 and re.search(r'[A-Za-z\u0600-\u06ff]',t.text)]
                if values:
                    # Choose aligned textual value column, avoid parallel translated noise columns.
                    x=min(t.box[0] for t in values)
                    values=[t for t in values if abs(t.box[0]-x)<.035]
                    text=' '.join(joined(row) for row in rows(values))
                    invoice.fields['supplier_name']=Value(text,evidence=values,issues=[basis+'；多行 Name 单元格，待核实'])
    if buyer:
        _set_vat(invoice,'buyer_vat_number',buyer,'明确 Buyer/Customer 区域')
        entities=[t for t in buyer if re.search(r'company|contracting|limited|ltd|شركة|مؤسسة',t.text,re.I)]
        if entities:
            invoice.fields['buyer_name']=Value(' '.join(dict.fromkeys(t.text for t in entities)),evidence=entities,issues=['买方区域文字候选；不替代软件顶部的当前公司名称'])
    else:
        invoice.fields['buyer_vat_number']=Value(issues=['无法确认 Buyer 区域，保留待核实'])
        invoice.fields['buyer_name']=Value(issues=['无法确认 Buyer 区域，保留待核实'])

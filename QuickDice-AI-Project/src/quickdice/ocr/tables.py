"""Recover table geometry first, then assign OCR to cells. No invoice/vendor answers."""
from collections import defaultdict
import re
from pathlib import Path
import numpy as np
from .schema import Token, Value, ITEM_FIELDS


def _merge(values,tolerance):
    clusters=[]
    for value in sorted(values):
        if clusters and value-np.median(clusters[-1])<tolerance:clusters[-1].append(value)
        else:clusters.append([value])
    return [float(np.median(c)) for c in clusters]


def grid_lines(image):
    import cv2
    gray=cv2.cvtColor(np.array(image.convert('RGB')),cv2.COLOR_RGB2GRAY)
    height,width=gray.shape
    binary=cv2.adaptiveThreshold(gray,255,cv2.ADAPTIVE_THRESH_GAUSSIAN_C,cv2.THRESH_BINARY_INV,31,13)
    lines={}
    for axis,kernel in [('vertical',(1,max(30,height//28))),('horizontal',(max(40,width//22),1))]:
        mask=cv2.morphologyEx(binary,cv2.MORPH_OPEN,cv2.getStructuringElement(cv2.MORPH_RECT,kernel))
        count,_,stats,_=cv2.connectedComponentsWithStats(mask,8)
        found=[]
        for x,y,w,h,area in stats[1:]:
            if axis=='vertical' and h>height*.045 and w<width*.018:
                found.append([float((x+w/2)/width),float(y/height),float((y+h)/height)])
            elif axis=='horizontal' and w>width*.18 and h<height*.015:
                found.append([float((y+h/2)/height),float(x/width),float((x+w)/width)])
        lines[axis]=found
    return lines


def _numbers(text):
    from .extraction import normalize
    text=re.sub(r'^\.(\d[\d,]*\.\d{2})$',r'\1',normalize(text).strip())
    return re.findall(r'(?<![\w.])-?\d+(?:,\d{3})*(?:\.\d+)?(?![\w.])',text)


def _role(text):
    from .extraction import normalize
    text=normalize(text).lower()
    text=re.sub(r'\s+',' ',text)
    if re.search(r'description|nature\s*of|goods\s*or|السلع|البيان|توصيف',text):return 'description'
    if re.search(r'quantity|\bqty\b|\bq[yt]\b|الكمية',text):return 'quantity'
    if re.search(r'unit\s*(?:price|rate)|\bu\.?p\.?r\.?\b|سعر\s*الوحدة',text):
        return 'discounted_unit_price' if re.search(r'after|discount',text) else 'unit_price'
    if re.search(r'total.*after.*discount|taxable|excl|\btax\.?a\b|خاضع',text):return 'line_amount'
    if re.search(r'sub\s*total|including|incl\.?\s*vat|i\.?s\.?i\.?vat|total\s*amount',text):return 'gross_amount'
    if re.search(r'vat\s*amount|tax\s*amount|\btax\s*\.?\s*a\b|مبلغ\s*الضريبة',text):return 'vat'
    if re.search(r'\bdisc(?:ount)?\b|الخصم',text):return 'discount'
    if re.search(r'tax\s*rate|\brate\b|^vat$|%',text):return 'vat_rate'
    if re.search(r'^unit$|\buom\b|الوحدة',text):return 'uom'
    if re.search(r'\bsku\b|^code(?:\s|$|\()|it\.?no|(?:item|product)\s*(?:code|no)|(?:رمز|كود|رقم)\s*(?:الصنف|المنتج)',text):return 'item_code'
    if re.search(r'^#|s[l1i]\.?\s*no|serial|^no\.?$',text):return 'serial_no'
    if re.search(r'^amount\b|^tax$',text):return 'ambiguous_amount'
    return 'unknown'


def _split_token(token,bounds):
    """Split merged numeric/quantity cells only; retain original text and approximate box provenance."""
    pieces=token.text.split()
    centers=[(a+b)/2 for a,b in zip(bounds,bounds[1:]) if
        min(b,token.box[2])-max(a,token.box[0])>min((token.box[2]-token.box[0])*.15,(b-a)*.3)]
    numeric=sum(bool(_numbers(p)) for p in pieces)
    if len(pieces)<2 or numeric==0 or len(centers)<2:return [token]
    if any(not re.fullmatch(r'[\d.,%+-]+|[A-Za-z]{1,8}',p) for p in pieces):return [token]
    if len(pieces)!=len(centers):return [token]
    result=[]
    for text,center in zip(pieces,centers):
        index=max(0,min(len(bounds)-2,int(np.searchsorted(bounds,center)-1)))
        result.append(Token(text,[max(bounds[index],token.box[0]),token.box[1],min(bounds[index+1],token.box[2]),token.box[3]],
            token.confidence,token.provider,token.page,token.text,'layout_cell_split_approximate'))
    return result


def recover_table(page):
    from PIL import Image
    from .extraction import rows,joined
    tokens=page.tokens or page.embedded
    desc=[t for t in tokens if re.search(r'description|nature\s*of\s*(?:goods|services)|توصيف|تفاصيل\s*السلع',t.text,re.I)]
    if not desc:return None
    image=None
    if page.image and Path(page.image).is_file():
        with Image.open(page.image) as source:image=source.convert('RGB')
    geometry=grid_lines(image) if image else {'vertical':[],'horizontal':[]}
    for anchor in desc:
        y=anchor.box[1]
        below=[row for row in rows(tokens) if min(t.box[1] for t in row)>anchor.box[3]+.002]
        dense=[row for row in below if sum(len(_numbers(t.text)) for t in row)>=3 and
               max(t.box[2] for t in row)-min(t.box[0] for t in row)>.25]
        if not dense:continue
        first=dense[0]
        body_start=min(t.box[1] for t in first)
        if body_start-y>.22:continue
        vertical=[x for x,top,bottom in geometry['vertical'] if top<body_start+.015 and bottom>body_start+.015 and top<y+.025]
        bounds=_merge(vertical,.006)
        method='detected_grid'
        if len(bounds)<4:
            # Borderless fallback: numeric body anchors + semantic header positions.
            numeric=[t for t in first if re.fullmatch(r'[\d.,%+\- ]+(?:[A-Za-z]{1,5})?',t.text.strip())]
            anchors=[(t.box[0]+t.box[2])/2 for t in numeric]
            description_body=[t for t in first if re.search(r'[A-Za-z\u0600-\u06ff]{3}',t.text) and t not in numeric]
            anchors.append(float(np.median([(anchor.box[0]+anchor.box[2])/2]+[(t.box[0]+t.box[2])/2 for t in description_body])))
            anchors=_merge(anchors,.022)
            if len(anchors)<3:continue
            bounds=[max(0,min(t.box[0] for t in tokens)-.01)]+[(a+b)/2 for a,b in zip(anchors,anchors[1:])]+[min(1,max(t.box[2] for t in first)+.02)]
            method='body_anchor_fallback'
        if len(bounds)>24:continue
        header_top=max(0,min(y,min((top for x,top,bottom in geometry['vertical'] if x>=bounds[0]-.01 and x<=bounds[-1]+.01 and top<y and bottom>body_start),default=y))-.005)
        # Limit an overly long grid extending above this actual semantic header.
        header_top=max(header_top,y-.055)-.004
        header=[t for t in tokens if header_top<t.box[1] and t.box[3]<body_start-.001 and bounds[0]-.01<(t.box[0]+t.box[2])/2<bounds[-1]+.01]
        cells=defaultdict(list)
        for t in header:
            col=max(0,min(len(bounds)-2,int(np.searchsorted(bounds,(t.box[0]+t.box[2])/2)-1)))
            cells[col].append(t)
        columns=[]
        for i,(left,right) in enumerate(zip(bounds,bounds[1:])):
            text=' '.join(joined(row) for row in rows(cells[i]))
            columns.append(dict(index=i,left=left,right=right,header=text,role=_role(text)))
        # Multi-level headers occasionally contain just Unit / Price in separate OCR boxes.
        for c in columns:
            text=c['header'].lower()
            if 'unit' in text and 'price' in text:
                c['role']='discounted_unit_price' if 'after' in text or 'discount' in text else 'unit_price'
        price=next((c['index'] for c in columns if c['role']=='unit_price'),None)
        rate=next((c['index'] for c in columns if c['role']=='vat_rate'),None)
        if price is not None and rate is not None:
            for c in columns:
                if re.search(r'\btax\s*\.?\s*a\b',c['header'],re.I):
                    c['role']='line_amount' if (c['index']-rate)*(price-rate)>0 else 'vat'
        for c in columns:
            if c['role']=='ambiguous_amount':
                if c['header'].strip().lower()=='tax':c['role']='vat'
                elif c['index']==len(columns)-1:c['role']='gross_amount'
        roles={c['role'] for c in columns}
        if not {'description','quantity','unit_price'}<=roles:continue
        summary=[t.box[1] for t in tokens if t.box[1]>body_start and re.search(r'total\s*(?:amount|qty|quantity)|grand\s*total|bank\s*details|amount\s*in\s*words',t.text,re.I)]
        ends=[bottom for x,top,bottom in geometry['vertical'] if abs(x-bounds[0])<.012 and top<y+.02 and bottom>body_start]
        end=min(summary+[min(ends) if ends else 1])
        body=[t for t in tokens if body_start-.004<=t.box[1]<end and bounds[0]-.01<(t.box[0]+t.box[2])/2<bounds[-1]+.01]
        # Numeric cells in Qty/Price determine line bands; description wraps do not create extra rows.
        qty=next(c for c in columns if c['role']=='quantity')
        price_col=next(c for c in columns if c['role']=='unit_price')
        numeric_anchors=[]
        for t in body:
            center=(t.box[0]+t.box[2])/2
            if (qty['left']-.004<center<qty['right']+.004 or price_col['left']-.004<center<price_col['right']+.004) and _numbers(t.text):
                numeric_anchors.append((t.box[1]+t.box[3])/2)
        ys=_merge(numeric_anchors,.008)
        if not ys:continue
        # Repeated scalar amount rows below the last Qty/Price anchor form a
        # summary, even when all its labels are Arabic or OCR-garbled.
        amount_cols=[c for c in columns if c['role'] in ('gross_amount','line_amount','vat')]
        summary_rows=[]
        for row in rows(body):
            if min(t.box[1] for t in row)<=ys[-1]+.035:continue
            values=[t for t in row if _numbers(t.text)]
            if len(values)==1 and any(c['left']<sum(values[0].box[::2])/2<c['right'] for c in amount_cols):summary_rows.append(row)
        summary_box=None
        if len(summary_rows)>=2:
            summary_start=min(t.box[1] for t in summary_rows[0])-.008
            end=min(end,summary_start)
            summary_box=[bounds[0],max(0,summary_start-.008),bounds[-1],min(.94,max(t.box[3] for row in summary_rows for t in row)+.055)]
            body=[t for t in body if t.box[1]<end]
        table_rows=[]
        for i,center in enumerate(ys):
            top=body_start-.004 if i==0 else (ys[i-1]+center)/2
            bottom=end if i==len(ys)-1 else (center+ys[i+1])/2
            row_cells=defaultdict(list)
            for original in body:
                yc=(original.box[1]+original.box[3])/2
                original_col=max(0,min(len(columns)-1,int(np.searchsorted(bounds,(original.box[0]+original.box[2])/2)-1)))
                if columns[original_col]['role']=='description':
                    threshold=original.box[1]+min(.022,original.box[3]-original.box[1])*.5+.003
                    target=max([j for j,value in enumerate(ys) if value<=threshold] or [0])
                else:target=min(range(len(ys)),key=lambda j:abs(ys[j]-yc))
                if target!=i:continue
                for t in _split_token(original,bounds):
                    col=max(0,min(len(columns)-1,int(np.searchsorted(bounds,(t.box[0]+t.box[2])/2)-1)))
                    row_cells[col].append(t)
            table_rows.append(dict(bbox=[bounds[0],top,bounds[-1],bottom],cells=dict(row_cells)))
        return dict(page=page.number,bbox=[bounds[0],header_top,bounds[-1],end],header_bbox=[bounds[0],header_top,bounds[-1],body_start],
            summary_bbox=summary_box,columns=columns,rows=table_rows,method=method,issues=['布局与商品行尚待人工核实']+(['无边框列位置由正文锚点估计'] if method!='detected_grid' else []))
    return None


def items_from_table(table):
    from .extraction import joined,rows,normalize,decimal_value
    items=[]
    for row in table['rows']:
        item={key:Value() for key in ITEM_FIELDS}
        assigned=defaultdict(list)
        if any(col['role']=='item_code' for col in table['columns']):item['item_code'].presence='column_present'
        for col in table['columns']:
            assigned[col['role']].extend(row['cells'].get(col['index'],[]))
        for role,ts in assigned.items():
            if role not in item or not ts:continue
            text=' '.join(joined(line) for line in rows(ts))
            if role=='item_code':text=' '.join(' '.join(t.text for t in line) for line in rows(ts))
            if role in ('description','item_code','serial_no','uom'):
                value=text
            else:
                numeric_tokens=[t for t in ts if '%' not in t.text] if role=='vat' else ts
                values=_numbers(' '.join(t.text for t in numeric_tokens))
                # Different values in one numeric cell remain ambiguous, never pick arbitrary first.
                unique=list(dict.fromkeys(decimal_value(v) for v in values))
                value=unique[0] if len(unique)==1 else None
            item[role]=Value(value,evidence=ts,candidates=[text],issues=['表格单元格结构提议，待核实'],presence='column_present' if role=='item_code' else 'unknown')
            if role=='vat':
                percent=[t for t in ts if '%' in t.text]
                if percent and not item['vat_rate'].value:
                    rates=list(dict.fromkeys(v for t in percent for v in _numbers(t.text)))
                    if len(rates)==1:item['vat_rate']=Value(rates[0],evidence=percent)
        # Serial numbers can share a detected borderless description cell; separate
        # only explicit narrow integer tokens preceding its alphabetic description.
        description_tokens=assigned.get('description',[])
        alpha=[t for t in description_tokens if re.search(r'[A-Za-z\u0600-\u06ff]',t.text)]
        serial=[t for t in description_tokens if re.fullmatch(r'\d{1,4}',t.text.strip()) and alpha and t.box[2]<min(a.box[0] for a in alpha)]
        if serial and not item['serial_no'].value:
            item['serial_no']=Value(' '.join(t.text for t in serial),evidence=serial)
            clean=[t for t in description_tokens if t not in serial]
            item['description']=Value(' '.join(joined(line) for line in rows(clean)),evidence=clean,issues=['跨行描述按数字行锚点关联，待核实'])
        quantity_ts=assigned.get('quantity',[])
        if not item['uom'].value and quantity_ts:
            unit=re.search(r'\d+(?:\.\d+)?\s*([A-Za-z]{1,8})\b',' '.join(t.raw_text or t.text for t in quantity_ts))
            if unit:item['uom']=Value(unit[1],evidence=quantity_ts)
        desc=item['description']
        if desc.value and item['quantity'].value is not None and item['unit_price'].value is not None:
            items.append(item)
        else:
            table['issues'].append('检测到数字行但字段不完整；不可视为完整商品行')
    table['candidate_rows']=len(table['rows'])
    table['extracted_rows']=len(items)
    return items


def extract_tables(pages):
    tables=[];items=[]
    for page in pages:
        table=recover_table(page)
        if table:
            items.extend(items_from_table(table));tables.append(table)
    return tables,items

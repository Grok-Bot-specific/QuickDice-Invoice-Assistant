"""Generated, fictitious bilingual invoice; never reads a business file."""
import base64,json,os
from io import BytesIO
_application=None

def fixture(blurred=False):
    global _application
    from PySide6.QtWidgets import QApplication
    from PySide6.QtGui import QImage,QPainter,QFont,QColor,QFontDatabase
    from PySide6.QtCore import Qt,QRect,QBuffer,QIODevice
    if QApplication.instance() is None:
        os.environ.setdefault('QT_QPA_PLATFORM','offscreen');_application=QApplication([])
    from pathlib import Path
    font_id=QFontDatabase.addApplicationFont(str(Path(os.environ.get('WINDIR','C:/Windows'))/'Fonts/arial.ttf'))
    if font_id<0:raise RuntimeError('合成测试字体不可用，禁止使用方框图测试模型')
    family=QFontDatabase.applicationFontFamilies(font_id)[0]
    expected={'supplier_invoice_no':'SYN-PA23-001','invoice_date':'2026-01-15','supplier_name':'TRAINING SUPPLIER - FICTIONAL','supplier_vat_number':'TRAINING-VAT-NOT-VALID','currency':'SAR','amount_before_tax':'65.00','vat_amount':'9.75','invoice_total':'74.75'}
    expected['supplier_address']=None
    rows=[dict(serial_no='1',item_code='SYN-A01',description='Training bolt\nMulti line description',quantity='2',unit_price='10.00',uom='EA',line_amount='20.00',vat='3.00'),dict(serial_no='2',item_code=None,description='Training spare part MODEL-55',quantity='1',unit_price='5.00',uom='EA',line_amount='5.00',vat='0.75'),dict(serial_no='3',item_code=None,description='Training service / خدمة تدريب',quantity='1',unit_price='25.00',uom='Job',line_amount='25.00',vat='3.75'),dict(serial_no='4',item_code=None,description='Training material / مواد تدريب',quantity='3',unit_price='5.00',uom='EA',line_amount='15.00',vat='2.25')]
    pngs=[]
    for index in range(2):
        image=QImage(1200,1500,QImage.Format.Format_RGB32);image.fill(QColor('white'));p=QPainter(image);p.setFont(QFont(family,20));p.setPen(QColor('black'))
        p.drawText(QRect(35,25,1130,80),Qt.TextFlag.TextWordWrap,'SYNTHETIC TEST ONLY - NOT A REAL FINANCIAL INVOICE\nبيانات تدريب اصطناعية فقط')
        p.setFont(QFont(family,16))
        y=140
        for key,value in expected.items():
            if value is not None:p.drawText(35,y,key+': '+value);y+=38
        p.drawText(35,y+20,f'Page {index+1} / 2 — same invoice, continued item table')
        headers=['SlNo','Code (SKU)','Description','Qty','Unit Price','UoM','Line Amount','VAT'] if index==0 else ['SlNo','Description','Qty','Unit Price','UoM','Line Amount','VAT']
        widths=[65,160,350,75,130,85,160,100] if index==0 else [65,510,75,130,85,160,100]
        y+=55
        for n,line in enumerate([None,*rows[index*2:index*2+2]]):
            x=25;height=90 if line is None else 150
            vals=headers if line is None else [line.get({'SlNo':'serial_no','Code (SKU)':'item_code','Description':'description','Qty':'quantity','Unit Price':'unit_price','UoM':'uom','Line Amount':'line_amount','VAT':'vat'}[h]) or '' for h in headers]
            for col,(value,width) in enumerate(zip(vals,widths)):
                p.drawRect(x,y,width,height);p.drawText(QRect(x+7,y+8,width-14,height-16),Qt.TextFlag.TextWordWrap,str(value))
                if index==0 and n==2 and col==1:
                    if blurred:
                        p.drawText(QRect(x+7,y+8,width-14,height-16),Qt.TextFlag.TextWordWrap,'SYN-B02');blur_box=(x+3,y+3,x+width-3,y+height-3)
                    else:p.fillRect(x+15,y+25,width-30,65,QColor('#A0A0A0'));p.drawText(x+18,y+120,'unreadable')
                x+=width
            y+=height
        p.drawText(35,y+60,'Code is not present in page 2 table. Do not infer it from MODEL-55.')
        p.end();buffer=QBuffer();buffer.open(QIODevice.OpenModeFlag.WriteOnly);image.save(buffer,'PNG');png=bytes(buffer.data())
        if index==0 and blurred:
            from PIL import Image,ImageFilter
            original=Image.open(BytesIO(png)).convert('RGB');region=original.crop(blur_box);region=region.resize((12,12)).resize(region.size).filter(ImageFilter.GaussianBlur(9));original.paste(region,blur_box);out=BytesIO();original.save(out,format='PNG');png=out.getvalue()
        pngs.append(png)
    import pymupdf
    pdf=pymupdf.open()
    for png in pngs:
        page=pdf.new_page(width=600,height=750)
        # 嵌入 PDF 用 JPEG 而不是 PNG：1200x1500 的 PNG 每页约 5MB，两页 10.8MB，
        # base64 后 14.4MB 逼近 Gemini 单请求上限，native_pdf 测试直接失败
        # （transport_or_json_failure，2026-11-20 定位）。JPEG q82 体积降到 1/8 左右，
        # 合成测试图只有文字和色块，压缩损失不影响判读。
        from PIL import Image as _Image
        from io import BytesIO as _BytesIO
        _buf=_BytesIO()
        _Image.open(_BytesIO(png)).convert('RGB').save(_buf,format='JPEG',quality=82,optimize=True)
        page.insert_image(page.rect,stream=_buf.getvalue())
    pdf.set_metadata(dict(title='SYNTHETIC ONLY — QuickDice Phase 2A.3'));pdf_bytes=pdf.tobytes();pdf.close()
    return dict(images=pngs,pdf=pdf_bytes,expected=dict(fields=expected,items=rows),synthetic=True)

def invoice_body(model,output_limit,blurred=False):
    from .gemini import body_for
    from .config import VisionConfig
    data=fixture(blurred);parts=[]
    for i,png in enumerate(data['images'],1):parts.extend([dict(text=f'Original synthetic page {i}'),dict(inlineData=dict(mimeType='image/png',data=base64.b64encode(png).decode()))])
    return body_for(parts,VisionConfig(model=model,max_output_tokens=output_limit))

def pdf_body(model,output_limit):
    data=fixture()
    return dict(contents=[dict(role='user',parts=[dict(text='SYNTHETIC PDF test. Read both pages. Return JSON with invoice_no, total and item_count, using printed values only.'),dict(inlineData=dict(mimeType='application/pdf',data=base64.b64encode(data['pdf']).decode()))])],generationConfig=dict(maxOutputTokens=output_limit,responseMimeType='application/json',responseJsonSchema=dict(type='object',properties=dict(invoice_no={'type':'string'},total={'type':'string'},item_count={'type':'integer'}),required=['invoice_no','total','item_count'])))

def evaluate(payload):
    data=fixture()['expected'];rows=[]
    if not isinstance(payload,dict):return dict(passed=False,checks=[],error='not_an_object')
    for key,value in data['fields'].items():rows.append(dict(field=key,expected=value,actual=(payload.get('fields',{}).get(key) or {}).get('value')))
    items=payload.get('items') or []
    rows.append(dict(field='item_count',expected=4,actual=len(items)))
    from ..ocr.schema import ITEM_FIELDS
    for i,line in enumerate(data['items']):
        for key in ITEM_FIELDS:rows.append(dict(field=f'items.{i}.{key}',expected=line.get(key),actual=((items[i].get(key) or {}).get('value') if i<len(items) else '__missing_row__')))
    for row in rows:row['correct']=row['actual']==row['expected']
    return dict(passed=all(r['correct'] for r in rows),checks=rows,correct=sum(r['correct'] for r in rows),total=len(rows),scope='synthetic_ground_truth_only',financial_accuracy=None)

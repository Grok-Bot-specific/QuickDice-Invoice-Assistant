"""AI-first request construction for an explicitly authorized invoice.

Offline preparation only: this module does not read credentials or send data.
Caller must validate model capability, authorize the exact batch and persist the
request outcome before using a real transport. A multipart overflow is rejected
rather than silently dropping pages.
"""
import base64,hashlib,json
from pathlib import Path
import pymupdf

VERSION='ai-first-prompt-v1'
ITEM_KEYS=('source_row_no','code','original_description','english_description','quantity','unit_price','original_uom','excel_uom','unit','line_amount','vat','source_page')
TOP=('invoice_info','supplier_info','accounting_suggestions','stock_group_suggestion','items','totals','discounts','filename_suggestion','extraction_warnings')
NESTED={
    'invoice_info':('supplier_invoice_no','invoice_date','supply_date'),
    'supplier_info':('supplier_name','supplier_name_en','supplier_vat_number','group_vat_no','street_name','additional_address','building_number','additional_number','postal_code','city','province_state','district','other_id_type','other_id','country_code'),
    'accounting_suggestions':('purchase_account','cost_center_account','chinese_purchase_summary'),
    'totals':('amount_before_tax','vat_amount','invoice_total')}

def response_schema():
    nullable={'anyOf':[{'type':'string'},{'type':'null'}]}
    def obj(keys):return {'type':'object','properties':{k:nullable for k in keys},'required':list(keys)}
    item=obj(ITEM_KEYS)
    for key in ('unit_source','unit_reason','code_status','code_evidence'):
        item['properties'][key]=nullable
    for key in ('source_page','excel_uom'):item['properties'][key]={'anyOf':[{'type':'integer'},{'type':'null'}]}
    fields={k:obj(v) for k,v in NESTED.items()}
    fields.update(stock_group_suggestion=nullable,items={'type':'array','items':item},
                  discounts={'type':'array','items':obj(('source_row_no','amount','description'))},
                  filename_suggestion=nullable,extraction_warnings={'type':'array','items':{'type':'string'}})
    fields['table_complete']={'type':'boolean'}
    return {'type':'object','properties':fields,'required':list(TOP)}

def cache_identity(company,pdf_sha,provider,model,prompt,rule_fingerprint):
    if not all((str(company),pdf_sha,provider,model,prompt,rule_fingerprint)):raise ValueError('缓存身份缺少必要字段')
    raw=json.dumps([VERSION,str(company),pdf_sha,provider,model,hashlib.sha256(prompt.encode('utf8')).hexdigest(),rule_fingerprint],ensure_ascii=False,separators=(',',':')).encode('utf8')
    return hashlib.sha256(raw).hexdigest()

def _enhance_jpeg(pix,quality):
    """扫描件高清化：自动对比度（去灰底）+ 锐化（UnsharpMask），再压 JPEG。失败就原样压缩，不影响识别。"""
    try:
        import io
        from PIL import Image, ImageFilter, ImageOps
        image=Image.frombytes('RGB',(pix.width,pix.height),pix.samples)
        image=ImageOps.autocontrast(image,cutoff=1)
        image=image.filter(ImageFilter.UnsharpMask(radius=2,percent=160,threshold=3))
        buffer=io.BytesIO();image.save(buffer,'JPEG',quality=quality);return buffer.getvalue()
    except Exception:
        return pix.tobytes('jpeg',jpg_quality=quality)

_OSD=[]                     # Tesseract 实例缓存：[provider] 或 [None]（不可用）
UPSIDE_DOWN_MIN_CONF=2.0    # 2026-12-07 实测：倒置票 OSD 置信度 3.0~5.4，正常票判 0°


def _upside_down(page):
    """扫描页是不是倒着扫的（180°）。本机 Tesseract 方向检测，不联网；检测不了就当正的。

    2026-12-07 实测：1124-1130 的 0523、S20261126-471/472 是倒置扫描件，DeepSeek 回
    「page is rendered upside down」、一个字段读不出 → ValueError 识别失败（Gemini 能读倒置页，换 DeepSeek 后暴露）。
    只处理 180°：90°/270° 没有实测样本，转错方向反而更糟。"""
    try:
        if not _OSD:
            try:
                from .ocr.providers import TesseractProvider
                _OSD.append(TesseractProvider())
            except Exception:
                _OSD.append(None)
        osd=_OSD[0]
        if osd is None:return False
        from PIL import Image
        pix=page.get_pixmap(matrix=pymupdf.Matrix(1.4,1.4),alpha=False)
        result=osd.orientation(Image.frombytes('RGB',(pix.width,pix.height),pix.samples)) or {}
        return int(result.get('orient_deg') or 0)==180 and float(result.get('orient_conf') or 0)>=UPSIDE_DOWN_MIN_CONF
    except Exception:
        return False


def prepare_input(*,pdf,root,company,expected_company,expected_sha,provider,model,capabilities,authorized,prompt,output_limit):
    if authorized is not True:raise ValueError('没有真实发票传输授权')
    if str(company)!=str(expected_company):raise ValueError('公司身份不匹配')
    source=Path(pdf).resolve(strict=True);base=Path(root).resolve(strict=True)
    if not source.is_relative_to(base) or source.suffix.casefold()!='.pdf':raise ValueError('源文件不属于当前公司的发票目录')
    raw=source.read_bytes();digest=hashlib.sha256(raw).hexdigest()
    if digest!=expected_sha:raise ValueError('PDF 哈希变化')
    if not prompt or not model or type(output_limit) is not int or output_limit<1:raise ValueError('提示词、模型或输出上限无效')
    with pymupdf.open(stream=raw,filetype='pdf') as document:
        if document.needs_pass or len(document)<1:raise ValueError('PDF 无法读取或已加密')
        pages=len(document)
        if provider=='gemini' and capabilities.get('native_pdf') is True:
            parts=[{'inlineData':{'mimeType':'application/pdf','data':base64.b64encode(raw).decode('ascii')}}];mode='native_pdf'
        elif provider in ('gemini','deepseek') and capabilities.get('image') is True:
            # 用 JPEG 而不是 PNG：200 DPI 的 A4 PNG 单页 1.5MB，多页扫描件直接撞
            # 18MB 请求上限（2026-11-21 实测 3/8 张票被拒）。JPEG q85 单页约 200KB。
            # 超过 20 页的长票再降 DPI：31 页在 200 DPI / q65 下 base64 是 15.7MB，
            # 低带宽上单单传输就超时（2026-11-21 实测 200s 没跑完）。150 DPI 体积约减半，
            # 200 DPI 的短票保持不动。
            long_doc = len(document) >= 20
            dpi = 150 if long_doc else 200
            quality = 65 if long_doc else 85
            # 2026-11-23 实测 INV-383（手机扫描件）：长边封顶 2200 像素，大幅面扫描页缩到约 90 DPI，
            # 细笔画的 3 被读成 1，首次识别和票号复核都错。用户要求高清化 + 锐化：
            # 页数少（≤5）时长边放到 3000；扫描页（无文字层）先自动拉对比度再锐化。
            cap = 2200 if len(document) > 5 else 3000
            parts=[]
            for index,page in enumerate(document,1):
                if not page.get_text().strip() and len(document)<=5 and _upside_down(page):
                    # 倒置扫描页先转正（只改内存里的副本，不动原 PDF），整页图和裁剪放大图都跟着正过来
                    page.set_rotation((page.rotation+180)%360)
                scale=min(dpi/72 if long_doc else 300/72,cap/max(page.rect.width,page.rect.height))
                pix=page.get_pixmap(matrix=pymupdf.Matrix(scale,scale),alpha=False)
                scanned=not page.get_text().strip()
                image=_enhance_jpeg(pix,quality) if scanned else pix.tobytes('jpeg',jpg_quality=quality)
                parts.extend([{'text':f'Original PDF page {index}'},{'inlineData':{'mimeType':'image/jpeg','data':base64.b64encode(image).decode('ascii')}}])
                if 'ENLARGED CROPS' in prompt and index in (1,len(document)):
                    # 用户 2026-11-25：票面模糊看不清时允许裁剪放大。首页（票头：票号/日期/VAT）与末页（合计）各切上下两半，
                    # 放大到长边约 3000 像素并锐化，和整页一起送，专门看清模糊的数字
                    for name,(top,bottom) in (('top half',(0.0,0.55)),('bottom half',(0.45,1.0))):
                        clip=pymupdf.Rect(page.rect.x0,page.rect.y0+page.rect.height*top,page.rect.x1,page.rect.y0+page.rect.height*bottom)
                        # 长边 2400：单页票整包约 10MB，多页票也留在 18MB 请求上限以内（3000 时单页票就到 12.9MB）
                        zoom=min(2400/max(clip.width,clip.height),6.0)
                        crop=_enhance_jpeg(page.get_pixmap(matrix=pymupdf.Matrix(zoom,zoom),alpha=False,clip=clip),85)
                        parts.extend([{'text':f'Enlarged and sharpened {name} of page {index} (blurry invoice): read printed digits exactly'},
                                      {'inlineData':{'mimeType':'image/jpeg','data':base64.b64encode(crop).decode('ascii')}}])
                if index==1 and 'INVOICE NUMBER CHECK' in prompt:
                    # 重读票号：另送第 1 页上半部分放大 2 倍、锐化（票号通常在这里），专门看清细笔画
                    crop=_enhance_jpeg(page.get_pixmap(matrix=pymupdf.Matrix(scale*2,scale*2),alpha=False,
                        clip=pymupdf.Rect(page.rect.x0,page.rect.y0,page.rect.x1,page.rect.y0+page.rect.height*0.45)),90)
                    parts.extend([{'text':'Enlarged and sharpened top part of page 1, for reading the printed invoice number exactly'},
                                  {'inlineData':{'mimeType':'image/jpeg','data':base64.b64encode(crop).decode('ascii')}}])
            mode='page_images'
        else:raise ValueError('模型输入能力未经验证')
    # Existing transports enforce a 19 MB serialized request limit. No silent
    # page truncation, file upload or unbounded retries when over that limit.
    body={'contents':[{'role':'user','parts':[{'text':prompt},*parts]}],
          'generationConfig':{'responseMimeType':'application/json','responseJsonSchema':response_schema(),'maxOutputTokens':output_limit,'temperature':0}}
    if len(json.dumps(body,ensure_ascii=False).encode('utf8'))>18_000_000:raise ValueError('请求超出适配器上限；尚未实现安全分组')
    return dict(body=body,mode=mode,source_sha256=digest,pages=list(range(1,pages+1)),company=str(company),provider=provider,model=model)

def validate_response(value,page_count):
    if not isinstance(value,dict) or any(k not in value for k in TOP):raise ValueError('JSON 缺少顶层字段')
    for k in ('invoice_info','supplier_info','accounting_suggestions','totals'):
        if not isinstance(value[k],dict):raise ValueError(k+' 必须为对象')
        for field in NESTED[k]:
            if field not in value[k] or (value[k][field] is not None and not isinstance(value[k][field],str)):raise ValueError(k+'.'+field+' 必须为字符串或 null')
            if isinstance(value[k][field],str) and value[k][field].strip().casefold() in ('n/a','unknown','unreadable'):raise ValueError('占位文字不得作为提取结果')
    if not isinstance(value['items'],list) or not value['items']:raise ValueError('没有商品明细')
    if not isinstance(value['discounts'],list) or not isinstance(value['extraction_warnings'],list) or any(not isinstance(x,str) for x in value['extraction_warnings']):raise ValueError('折扣或警告格式错误')
    for discount in value['discounts']:
        if not isinstance(discount,dict) or any(k not in discount or (discount[k] is not None and not isinstance(discount[k],str)) for k in ('source_row_no','amount','description')):raise ValueError('折扣字段格式错误')
    for key in ('stock_group_suggestion','filename_suggestion'):
        if value[key] is not None and not isinstance(value[key],str):raise ValueError(key+' 必须为字符串或 null')
    for row in value['items']:
        if not isinstance(row,dict) or any(k not in row for k in ITEM_KEYS):raise ValueError('商品字段缺失')
        for key in ITEM_KEYS:
            entry=row[key]
            if key=='source_page':
                if entry is not None and (type(entry) is not int or not 1<=entry<=page_count):raise ValueError('来源页无效')
            elif key=='excel_uom':
                if entry is not None and (type(entry) is not int or entry != 1):raise ValueError('ERP UoM 建议不符合配置')
            elif entry is not None and not isinstance(entry,str):raise ValueError('票面原始值必须为字符串或 null')
            if isinstance(entry,str) and entry.strip().casefold() in ('n/a','unknown','unreadable'):raise ValueError('占位文字不得作为提取结果')
    return value

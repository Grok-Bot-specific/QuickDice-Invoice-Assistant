"""Optional lightweight local check. Images are transient; evidence stays JSON."""
import json
from pathlib import Path
from hashlib import sha256
import pymupdf
from .ocr.pipeline import atomic_json
from .ocr.document import analyze_page,render
from .ocr.schema import PageResult,PageKind
from .ocr.extraction import extract_invoice
from .ocr.providers import create_provider

def check(source,company,output,cancelled=lambda:False):
    source=Path(source);digest=sha256(source.read_bytes()).hexdigest()
    base=Path(output)/('company-'+sha256(str(company).encode()).hexdigest()[:16])/'fast-seven/ocr'
    target=base/(digest+'-light-v1.json')
    if target.exists():
        data=json.loads(target.read_text(encoding='utf8'))
        if data.get('sha256')!=digest or str(data.get('company_id'))!=str(company):raise ValueError('OCR 缓存身份不符')
        return data
    pages=[];provider=None
    with pymupdf.open(source) as pdf:
        for page in pdf:
            if cancelled():raise InterruptedError('已暂停')
            kind,embedded,quality=analyze_page(page)
            result=PageResult(page.number+1,str(kind),int(page.rect.width),int(page.rect.height),'',embedded=embedded,quality=quality)
            if kind!=PageKind.TEXT:
                if provider is None:provider=create_provider('rapid-en')
                image=render(page,180)
                try:
                    result.width,result.height=image.size;result.tokens=provider.recognize(image,page.number+1)
                finally:image.close()
            pages.append(result)
    result=extract_invoice(str(source),digest,str(company),pages).to_dict()
    atomic_json(target,result)
    return result

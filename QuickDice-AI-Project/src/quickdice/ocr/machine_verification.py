"""Conservative, evidence-bound verification; scanned images fail closed.

This initial provider only handles simple visible native PDF text. It does not
infer absence, certify scanned images, or treat OCR/model agreement as proof.
It produces no human signature and never mutates an extraction or PDF.
"""
from datetime import datetime,timezone
from hashlib import sha256
from pathlib import Path
import json,sqlite3
import pymupdf

VERSION='visible-native-text-v1'

def verify_cell(*,pdf,company,document_company,document_sha,page,field,value,cell_bbox,header_bbox,header_text,row_bbox,row_anchor_bbox,row_anchor,candidates):
    result=dict(status='needs_review',method=VERSION,company=str(company),pdf_sha256=document_sha,page=page,field=field,
                value=value,verified_at=None,reason='',human_confirmed=False)
    def reject(reason):result['reason']=reason;return result
    if str(company)!=str(document_company):return reject('公司身份不一致')
    if not isinstance(value,str) or not value or value.strip()!=value:return reject('缺失或原始字符不明确')
    if field=='item_code' and any(c in value for c in '0Oo'):return reject('编码含易混淆字符，缺少独立图像字形验证')
    if len({str(c.get('provider')) for c in candidates if c.get('value')==value and c.get('provider') and c.get('model')})<2 or any(c.get('value')!=value or not c.get('model') for c in candidates):return reject('独立候选、模型版本不足或存在冲突')
    path=Path(pdf)
    try:
        if not path.is_file() or sha256(path.read_bytes()).hexdigest()!=document_sha:return reject('PDF 哈希不匹配')
        with pymupdf.open(path) as doc:
            if type(page) is not int or page<1 or page>len(doc):return reject('页码无效')
            pg=doc[page-1];boxes=[pymupdf.Rect(x) for x in (cell_bbox,header_bbox,row_bbox,row_anchor_bbox)]
            cell,header,row,anchor=boxes
            if any(b.is_empty or b.is_infinite or not pg.rect.contains(b) for b in boxes):return reject('证据区域无效')
            if not row.contains(cell) or not row.contains(anchor) or not header.y1<row.y0 or not (header.x0<=cell.x0 and cell.x1<=header.x1):return reject('表头、商品行与单元格关系不明确')
            if pg.get_images(full=True) or pg.get_drawings() or list(pg.annots() or []):return reject('扫描、覆盖图形或注释页面尚无可靠像素核验')
            traces=pg.get_texttrace()
            if not traces:return reject('缺少可见字形')
            if any(s.get('type') not in (0,1,2) or s.get('opacity',1)<.999 or all(v>.95 for v in s.get('color',(1,1,1))) for s in traces):return reject('页面包含不可见或低对比文字')
            def words(box):
                return [w for w in pg.get_text('words') if box.contains(pymupdf.Rect(w[:4]))]
            text=lambda box:' '.join(w[4] for w in words(box))
            if text(cell)!=value or text(header)!=header_text or text(anchor)!=row_anchor:return reject('票面文字、表头或行标识不一致')
            cell_words=words(cell);anchor_words=words(anchor)
            if len(anchor_words)!=1 or not cell_words:return reject('行标识或单元格定位不唯一')
            anchor_box=pymupdf.Rect(anchor_words[0][:4]);line=pymupdf.Rect(cell_words[0][:4])
            if min(anchor_box.y1,line.y1)-max(anchor_box.y0,line.y0) <= .4*min(anchor_box.height,line.height):return reject('行标识与字段不在同一行')
            if not row_anchor or sum(w[4]==row_anchor for w in pg.get_text('words'))!=1:return reject('商品行标识无法唯一定位')
            if field not in ('item_code','description','quantity','unit_price','uom','unit'):return reject('字段不属于支持的商品表范围')
            supported={'item_code':('Code','SKU','Item Code','Product Code'), 'description':('Description',), 'quantity':('Quantity','Qty'), 'unit_price':('Unit Price',), 'uom':('UoM','UOM'), 'unit':('Unit',)}
            if header_text not in supported[field]:return reject('表头与目标字段不匹配')
    except (OSError,ValueError,TypeError,RuntimeError):return reject('PDF 或证据不可读取')
    result.update(status='machine_verified',verified_at=datetime.now(timezone.utc).isoformat(),reason='可见原生文本与独立候选精确一致；表头和唯一行标识已定位',
                  evidence=dict(cell_bbox=list(cell_bbox),header_bbox=list(header_bbox),header_text=header_text,row_bbox=list(row_bbox),row_anchor_bbox=list(row_anchor_bbox),row_anchor=row_anchor),
                  candidates=[dict(c) for c in candidates])
    return result


class MachineProofStore:
    """Append-only machine evidence; separate from human annotations.

    A stored result is diagnostic only; any future export gate must recompute
    verification and independently validate candidate provenance and ownership.
    """
    def __init__(self,path):
        self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True)
        with sqlite3.connect(self.path) as db:
            db.execute('CREATE TABLE IF NOT EXISTS machine_checks (id INTEGER PRIMARY KEY, company TEXT NOT NULL, pdf_sha TEXT NOT NULL, result_json TEXT NOT NULL, created TEXT NOT NULL)')
    def check_and_record(self,**arguments):
        result=verify_cell(**arguments)
        with sqlite3.connect(self.path) as db:
            db.execute('INSERT INTO machine_checks(company,pdf_sha,result_json,created) VALUES (?,?,?,?)',
                       (str(arguments['company']),str(arguments['document_sha']),json.dumps(result,ensure_ascii=False),datetime.now(timezone.utc).isoformat()))
        return result
    def results(self,company,pdf_sha):
        with sqlite3.connect(self.path) as db:
            return [json.loads(r[0]) for r in db.execute('SELECT result_json FROM machine_checks WHERE company=? AND pdf_sha=? ORDER BY id',(str(company),str(pdf_sha)))]

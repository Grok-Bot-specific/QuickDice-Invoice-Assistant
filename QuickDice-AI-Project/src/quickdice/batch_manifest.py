"""Read-only full-directory inventory for Phase 2A.4; never calls a cloud service."""
import hashlib,os,json
from pathlib import Path
import pymupdf


def digest(path):
    h=hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''):h.update(block)
    # 方向矫正会用转正后的文件替换原件：换回原件指纹，已识别的票不重复识别（2026-12-05，见 orient_alias）
    from .orient_alias import resolve
    return resolve(h.hexdigest())


def reusable_result(candidate,row,company,signature):
    """Reject cross-company, changed source, changed OCR version or incomplete cache."""
    try:
        candidate=Path(candidate)
        if not candidate.is_file() or digest(Path(row['source']))!=row['sha256']:return None
        data=json.loads(candidate.read_text(encoding='utf-8'))
        if data.get('sha256')!=row['sha256'] or str(data.get('company_id'))!=str(company):return None
        if Path(data['source_pdf']).resolve()!=Path(row['source']).resolve() or len(data.get('pages',[]))!=row['pages']:return None
        if any(not page.get('image') or not Path(page['image']).is_file() for page in data['pages']):return None
        if not all((candidate.parent/f'page-{i}-{signature}.json').is_file() for i in range(1,row['pages']+1)):return None
        return data
    except (OSError,ValueError,KeyError,TypeError):return None


EXCLUDED_DIRS = {"corrected", "output", "preflight", "_archive"}


def scan(root):
    root=Path(root).resolve(strict=True)
    if not root.is_dir():raise ValueError('发票根目录不是文件夹')
    records=[];directory_errors=[]
    def onerror(exc):directory_errors.append(dict(path=str(exc.filename),error=type(exc).__name__))
    for folder,dirs,files in os.walk(root,followlinks=False,onerror=onerror):
        # 跳过 corrected/：那是「矫正 PDF 方向」写出的副本，不是新票。
        # 不排除的话同一张票会被扫两遍、识别两遍，耗时直接翻倍
        # （2026-11-20 实测：目录 7 张 PDF，界面显示 4/14）。
        dirs[:]=sorted(d for d in dirs
                       if not (Path(folder)/d).is_symlink()
                       and not (Path(folder)/d).is_junction()
                       and d.lower() not in EXCLUDED_DIRS)
        for name in sorted(files):
            path=Path(folder)/name
            if path.suffix.lower()!='.pdf':continue
            record=dict(relative_path=str(path.relative_to(root)),source=str(path),sha256=None,bytes=None,pages=None,page_types=[],status='pending',error=None,cost_center=path.parent.name)
            try:
                if path.is_symlink() or not path.resolve(strict=True).is_relative_to(root):raise ValueError('链接或路径越界')
                record['bytes']=path.stat().st_size;record['sha256']=digest(path)
                with pymupdf.open(path) as document:
                    if document.needs_pass:raise ValueError('PDF 已加密')
                    record['pages']=len(document)
                    from .ocr.document import analyze_page
                    for page in document:
                        try:kind,_,_=analyze_page(page);record['page_types'].append(str(kind))
                        except Exception as exc:record['page_types'].append('unknown');record['error']='页面类型检查失败：'+type(exc).__name__
                if not record['pages']:raise ValueError('PDF 没有页面')
            except Exception as exc:
                record['status']='failed';record['error']=f'{type(exc).__name__}: {str(exc)[:160]}'
            records.append(record)
    records.sort(key=lambda r:r['relative_path'].casefold())
    return dict(root=str(root),files=records,directory_errors=directory_errors,complete=not directory_errors,pdf_count=len(records),page_count=sum(r['pages'] or 0 for r in records),bytes=sum(r['bytes'] or 0 for r in records))

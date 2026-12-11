"""Real PDFs only. Raw outputs and timings, never a fabricated accuracy score."""
import argparse
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import platform
import sys
import time
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'src'))
from quickdice.ocr.document import analyze_page, quality, render
from quickdice.ocr.providers import create_provider


def main():
    import pymupdf as fitz
    import psutil
    parser=argparse.ArgumentParser()
    parser.add_argument('--provider', choices=['tesseract','rapid-en','rapid-arabic'], required=True)
    parser.add_argument('--root', type=Path, default=ROOT/'Sample-Invoices')
    args=parser.parse_args()
    destination=ROOT/'docs/phase2a/benchmark'/args.provider
    destination.mkdir(parents=True,exist_ok=True)
    peak=[0]
    stop=threading.Event()
    def monitor():
        while not stop.wait(.1):
            peak[0]=max(peak[0],psutil.Process().memory_info().rss)
    threading.Thread(target=monitor,daemon=True).start()
    start=time.perf_counter()
    provider=create_provider(args.provider)
    initialization=time.perf_counter()-start
    rows=[]
    for pdf in sorted(args.root.rglob('*.pdf')):
        filehash=sha256(pdf.read_bytes()).hexdigest()
        with fitz.open(pdf) as doc:
            for page in doc:
                base=f'{filehash[:12]}-p{page.number+1}'
                t=time.perf_counter()
                image=render(page)
                render_s=time.perf_counter()-t
                previews=destination.parent/'previews'
                previews.mkdir(exist_ok=True)
                image.save(previews/(base+'.png'))
                kind,embedded,info=analyze_page(page)
                t=time.perf_counter()
                tokens=provider.recognize(image,page.number+1)
                seconds=time.perf_counter()-t
                row=dict(pdf=str(pdf.relative_to(ROOT)),sha256=filehash,page=page.number+1,kind=kind,
                    render_seconds=render_s,ocr_seconds=seconds,quality=quality(image),analysis=info,
                    tokens=[asdict(x) for x in tokens],image=str(previews/(base+'.png')))
                (destination/(base+'.json')).write_text(json.dumps(row,ensure_ascii=False,indent=2),encoding='utf-8')
                (destination/(base+'.txt')).write_text('\n'.join(x.text for x in tokens),encoding='utf-8')
                rows.append({k:v for k,v in row.items() if k!='tokens'}|{'token_count':len(tokens)})
                print(args.provider,pdf.name,page.number+1,round(seconds,2),len(tokens),flush=True)
    stop.set()
    report=dict(provider=provider.name,fingerprint=provider.fingerprint,initialization_seconds=initialization,
                peak_rss_bytes=peak[0],platform=platform.platform(),cpu=platform.processor(),
                pages=rows,accuracy=None,accuracy_status='Not evaluated: field-level human transcription not yet confirmed',
                sample_basis='User confirmed original PDFs are authoritative; no machine-generated ground truth')
    (destination/'summary.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')


if __name__=='__main__':
    main()

"""Apply generic parser to real benchmark outputs, generate unconfirmed annotation sheets."""
from pathlib import Path
import json
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
from quickdice.ocr.pipeline import hydrate_page, atomic_json
from quickdice.ocr.extraction import extract_invoice
from quickdice.ocr.repository import ReviewRepository
from quickdice.ocr.schema import BASIC_FIELDS


def main():
    base=ROOT/'docs/phase2a'
    summaries=[]
    truth_paths=set()
    for provider in ('tesseract','rapid-en','rapid-arabic'):
        groups={}
        for path in (base/'benchmark'/provider).glob('*-p*.json'):
            row=json.loads(path.read_text('utf-8'))
            groups.setdefault(row['sha256'],[]).append(row)
        for sha,pages in groups.items():
            pages.sort(key=lambda p:p['page'])
            document_pages=[hydrate_page(dict(number=p['page'],kind=p['kind'],width=p['quality']['width'],height=p['quality']['height'],image=p['image'],tokens=p['tokens'],embedded=[],quality=p['quality'],attempts=[{'provider':provider}],elapsed=p['ocr_seconds'])) for p in pages]
            invoice=extract_invoice(ROOT/pages[0]['pdf'],sha,'1',document_pages)
            dest=base/'structured'/provider/sha[:12]/'invoice.json'
            atomic_json(dest,invoice.to_dict())
            repo=ReviewRepository(base/'structured'/provider/'review.sqlite3')
            repo.job('1',sha,invoice.source_pdf,'needs_review',dest)
            summaries.append(dict(provider=provider,pdf=Path(invoice.source_pdf).name,
                proposed_fields={k:v.value for k,v in invoice.fields.items() if k in BASIC_FIELDS},
                item_proposals=len(invoice.items),missing_fields=[k for k in BASIC_FIELDS if invoice.fields[k].value is None],
                warnings=invoice.issues,accuracy=None))
            truth=base/'annotations'/(sha[:12]+'.json')
            truth_paths.add(str(truth))
            if not truth.exists():
                atomic_json(truth,dict(sha256=sha,pdf=invoice.source_pdf,confirmed=False,reviewer='',
                    basis='Original PDF authoritative per user; values below must be independently transcribed and confirmed',
                    fields={key:dict(value=None,confirmed=False) for key in BASIC_FIELDS},items_confirmed=False,items=[]))
    atomic_json(base/'structured-summary.json',summaries)
    print(json.dumps(summaries,ensure_ascii=False,indent=2))


if __name__=='__main__':main()

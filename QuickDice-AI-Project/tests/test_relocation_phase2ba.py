import hashlib
from pathlib import Path
from quickdice import relocation


def test_relocates_only_known_existing_project_paths_with_hash(tmp_path,monkeypatch):
    monkeypatch.setattr(relocation,'ROOT',tmp_path)
    document=tmp_path/'Sample-Invoices'/'invoice.pdf';document.parent.mkdir();document.write_bytes(b'original invoice')
    old=r'D:\QuickDice-AI-Project\Sample-Invoices\invoice.pdf'
    digest=hashlib.sha256(document.read_bytes()).hexdigest()
    assert relocation.relocated(old,expected_sha=digest)==document
    assert str(relocation.relocated(old,expected_sha='0'*64))==old
    assert str(relocation.relocated(r'D:\other\invoice.pdf'))==r'D:\other\invoice.pdf'
    assert str(relocation.relocated(r'D:\QuickDice-AI-Project\missing'))==r'D:\QuickDice-AI-Project\missing'
    assert str(relocation.relocated(r'D:\QuickDice-AI-Project\..\outside.pdf'))==r'D:\QuickDice-AI-Project\..\outside.pdf'


def test_other_company_candidates_are_not_read_from_project_index(tmp_path):
    from quickdice.vision.ledger import VisionLedger
    ledger=VisionLedger(tmp_path/'vision.sqlite3')
    assert ledger.results('other-company','unknown-sha')==[]


def test_moved_task_is_reused_without_rewriting_history(tmp_path,monkeypatch):
    from quickdice.storage import Store
    from quickdice.scanner import ScannedInvoice
    monkeypatch.setattr(relocation,'ROOT',tmp_path)
    root=tmp_path/'Sample-Invoices';root.mkdir();pdf=root/'invoice.pdf';pdf.write_bytes(b'invoice')
    digest=hashlib.sha256(pdf.read_bytes()).hexdigest();store=Store(tmp_path/'tasks.sqlite3');company=store.company('TEST')
    invoice=ScannedInvoice(pdf,Path('invoice.pdf'),'centre',digest)
    assert store.enqueue(company,root,[invoice])==1
    oldroot=r'D:\QuickDice-AI-Project\Sample-Invoices';oldsource=oldroot+r'\invoice.pdf'
    with store.connection() as db:db.execute('update tasks set scan_root=?,source=?',(oldroot,oldsource))
    assert store.enqueue(company,root,[invoice])==0
    task=store.tasks(company)[0];assert task['source']==str(pdf) and task['historical_source']==oldsource
    with store.connection() as db:assert db.execute('select source from tasks').fetchone()[0]==oldsource

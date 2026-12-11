from pathlib import Path
import json
import sqlite3
import pytest
from cli_anything.quickdice.utils.quickdice_backend import PROJECT, Backend
from quickdice.storage import Store
from quickdice.domain import CompanyConfig


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    import pymupdf
    from openpyxl import Workbook
    from quickdice.excel import HEADERS
    root = tmp_path / 'isolated'; root.mkdir()
    incoming = root / 'in'; incoming.mkdir()
    for name in ('nested/one.pdf', 'two.PDF'):
        target = incoming / name; target.parent.mkdir(exist_ok=True)
        doc = pymupdf.open(); page = doc.new_page()
        page.insert_text((30, 30), 'SYNTHETIC CLI TEST ' + name)
        doc.save(target); doc.close()
    template = root / 'template.xlsx'
    book = Workbook(); book.active.append(HEADERS); book.save(template); book.close()
    store = Store(root / 'data/quickdice.sqlite3')
    company = store.company('SYNTHETIC COMPANY')
    other = store.company('OTHER SYNTHETIC COMPANY')
    config = CompanyConfig(invoice_root=str(incoming), output_root=str(root / 'out'), template_path=str(template))
    store.save_config(company, config)
    with sqlite3.connect(root / 'data/ui-state.sqlite3') as db:
        db.execute('CREATE TABLE ui_preferences(company TEXT,key TEXT,value TEXT)')
        db.execute('INSERT INTO ui_preferences VALUES (?,?,?)', ('', 'last_company', json.dumps(company)))
    monkeypatch.setenv('QUICKDICE_PROJECT_ROOT', str(root))
    return root, store, company, other

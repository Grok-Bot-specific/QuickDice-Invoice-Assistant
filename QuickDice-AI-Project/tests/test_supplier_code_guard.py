"""2026-12-06 实测：建档后把 Voucher Date「13-Dec-2026」当成供应商代码写进 Suppliers.xlsx。
供应商代码只认 L 开头加数字；台账里同一 VAT 的坏代码要被真代码改掉。"""
import sys
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import erp_entry as e  # noqa: E402


class _R:
    def __init__(self, left, top):
        self.left, self.top = left, top


def test_read_supplier_code_skips_dates(monkeypatch):
    monkeypatch.setattr(e, "edits", lambda form: [(_R(380, 110), "13-Dec-2026"), (_R(640, 110), "L02324")])
    assert e.read_supplier_code(object()) == "L02324"
    monkeypatch.setattr(e, "edits", lambda form: [(_R(380, 110), "13-Dec-2026")])
    assert e.read_supplier_code(object()) == ""


def _book(tmp_path, rows):
    wb = Workbook()
    ws = wb.active
    ws.append(["Account Code", "Supplier Account/Cash Account", "Account Head (Arabic)", "SupplierVATNo", "RecordStatus"])
    for r in rows:
        ws.append(r)
    wb.save(tmp_path / "Suppliers.xlsx")
    return tmp_path / "Suppliers.xlsx"


ENTRY = {"supplier_vat": "377976217700003", "supplier_name": "وجهة الحدث للتجارة",
         "supplier_details": {"supplier_name_arabic": "وجهة الحدث للتجارة"}}


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("QUICKDICE_COMPANY", "DEMO")
    monkeypatch.setenv("QUICKDICE_REFERENCE_ROOT", str(tmp_path))
    monkeypatch.setattr(e, "log", lambda *a, **k: None)
    monkeypatch.setattr(e, "english_supplier_name", lambda entry: "Wajhat Al Hadath Trading Est")
    return tmp_path


def test_append_refuses_non_code(env):
    book = _book(env, [])
    assert e.append_reference_supplier(ENTRY, "13-Dec-2026") == "failed"
    assert load_workbook(book).active.max_row == 1


def test_append_repairs_bad_code_for_same_vat(env):
    book = _book(env, [["13-Dec-2026", "Wajhat", "وجهة", 377976217700003, None]])
    assert e.append_reference_supplier(ENTRY, "L02324") == "appended"
    ws = load_workbook(book).active
    assert ws.max_row == 2 and ws.cell(2, 1).value == "L02324"


def test_enter_blocks_non_code_supplier_before_opening_form(monkeypatch):
    monkeypatch.setattr(e, "log", lambda *a, **k: None)
    data = {"26-200-000151": {"supplier_account": "01-Nov-2026", "invoice_date": "2026-11-01", "source_pdf": "x.pdf"}}
    with pytest.raises(RuntimeError, match="不是 L 开头"):
        e.enter(data, "26-200-000151")

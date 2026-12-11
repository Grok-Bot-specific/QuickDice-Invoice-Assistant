"""R-106（用户 2026-12-06）：老供应商代码在 ERP 里选不上 → 强制新建，台账改用新代码。"""
import json
import sys
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import batch_entry as b  # noqa: E402
import erp_entry as e  # noqa: E402


def test_force_list_read_and_drop(monkeypatch, tmp_path):
    f = tmp_path / "force-new-supplier.json"
    f.write_text(json.dumps(["00274406_1074", "X"]), "utf-8")
    monkeypatch.setattr(e, "FORCE_NEW_SUPPLIER_FILE", f)
    monkeypatch.setattr(e, "log", lambda *a, **k: None)
    assert e.force_new_supplier_keys() == {"00274406_1074", "X"}
    e.drop_force_new_supplier("00274406_1074")
    assert json.loads(f.read_text("utf-8")) == ["X"]
    monkeypatch.setattr(e, "FORCE_NEW_SUPPLIER_FILE", tmp_path / "missing.json")
    assert e.force_new_supplier_keys() == set()


@pytest.fixture
def book(monkeypatch, tmp_path):
    wb = Workbook()
    ws = wb.active
    ws.append(["Account Code", "Supplier Account/Cash Account", "Account Head (Arabic)", "SupplierVATNo", "RecordStatus"])
    ws.append(["L02373", "Saudi Readymix Concrete Co.", "شركة السعودية للخرسانة الجاهزة", 300927012300003, None])
    wb.save(tmp_path / "Suppliers.xlsx")
    monkeypatch.setenv("QUICKDICE_COMPANY", "DEMO")
    monkeypatch.setenv("QUICKDICE_REFERENCE_ROOT", str(tmp_path))
    monkeypatch.setattr(e, "log", lambda *a, **k: None)
    monkeypatch.setattr(e, "english_supplier_name", lambda entry: "Saudi Readymix Concrete Co.")
    return tmp_path / "Suppliers.xlsx"


ENTRY = {"supplier_vat": "300927012300003", "supplier_name": "شركة السعودية للخرسانة الجاهزة",
         "supplier_details": {"supplier_name_arabic": "شركة السعودية للخرسانة الجاهزة"}}


def test_replace_swaps_old_code(book):
    assert e.append_reference_supplier(ENTRY, "L02380", replace=True) == "appended"
    ws = load_workbook(book).active
    assert ws.max_row == 2 and ws.cell(2, 1).value == "L02380"


def test_without_replace_keeps_old_code(book):
    assert e.append_reference_supplier(ENTRY, "L02380") == "exists"
    assert load_workbook(book).active.cell(2, 1).value == "L02373"


def test_force_new_failure_is_not_retried():
    assert any(k in "强制新建供应商失败：ERP 说同名供应商已存在（L02373）" for k in b.DATA_ERRORS)

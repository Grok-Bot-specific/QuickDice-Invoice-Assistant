"""A1：新供应商建档后追加 Suppliers.xlsx 的离线测试。

只测台账读写，不碰 ERP 窗口：erp_entry 顶层只 import pywinauto，不会操作窗口（2026-11-22 实测）；
log 被替换掉，避免写 docs/phase3/ENTRY-LOG.md 和时间线文件。
"""
from pathlib import Path
import sys

import pytest

openpyxl = pytest.importorskip("openpyxl")
pytest.importorskip("pywinauto")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from quickdice.references import best_match, load_references

HEADERS = ["Account Code", "Supplier Account/Cash Account", "Account Head (Arabic)", "SupplierVATNo", "RecordStatus"]


@pytest.fixture
def erp(monkeypatch, tmp_path):
    import erp_entry
    lines = []
    monkeypatch.setattr(erp_entry, "log", lines.append)
    monkeypatch.setattr(erp_entry, "stamp", lambda *args, **kwargs: None)
    erp_entry._TICKET_WARNINGS.clear()
    root = tmp_path / "Company A"
    root.mkdir()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(HEADERS)
    # 和真实台账一样类型混杂：int、带空格的 str、空
    ws.append(["L00007", "Alpha Trading", "ألفا", 300000000000003, ""])
    ws.append(["L00005", "Beta Co", "بيتا", " 377777777777773 ", ""])
    ws.append(["L00002", "Gamma", "جاما", None, ""])
    wb.save(root / "Suppliers.xlsx")
    monkeypatch.setenv("QUICKDICE_COMPANY", "Company A")
    monkeypatch.setenv("QUICKDICE_REFERENCE_ROOT", str(root))
    yield erp_entry, root / "Suppliers.xlsx", lines
    erp_entry._TICKET_WARNINGS.clear()


def _entry(vat, name="مورد جديد", en="New Supplier"):
    return {"supplier_vat": vat, "supplier_name": name,
            "supplier_details": {"supplier_name_arabic": name, "supplier_name_en": en}}


def _row_count(book):
    wb = openpyxl.load_workbook(book)
    try:
        return wb.active.max_row
    finally:
        wb.close()


@pytest.mark.parametrize("vat", ["300000000000003", " 300000000000003 ", "٣٠٠٠٠٠٠٠٠٠٠٠٠٠٣", "377777777777773"])
def test_existing_vat_is_not_appended_again(erp, vat):
    erp_entry, book, _lines = erp
    assert erp_entry.append_reference_supplier(_entry(vat), "L04444") == "exists"
    assert _row_count(book) == 4
    assert erp_entry._TICKET_WARNINGS == []


def test_new_vat_appended_as_int_and_matched_by_references(erp):
    erp_entry, book, _lines = erp
    assert erp_entry.append_reference_supplier(_entry("344444444444443"), "L04444") == "appended"
    wb = openpyxl.load_workbook(book)
    last = [c.value for c in wb.active[wb.active.max_row]]
    wb.close()
    assert last[0] == "L04444"
    assert last[3] == 344444444444443 and isinstance(last[3], int)
    bundle = load_references(book.parent)
    match = best_match({"supplier_vat_number": "344444444444443", "supplier_name": "whatever"}, bundle.suppliers)
    assert match.status == "exact" and match.code == "L04444"
    # 再跑一次：判重生效，不重复追加
    assert erp_entry.append_reference_supplier(_entry("344444444444443"), "L04444") == "exists"


def test_write_failure_is_visible_to_caller(erp, monkeypatch):
    erp_entry, _book, lines = erp

    def boom(self, filename):
        raise PermissionError("locked")

    monkeypatch.setattr(openpyxl.Workbook, "save", boom)
    assert erp_entry.append_reference_supplier(_entry("344444444444443"), "L04444") == "failed"
    assert any(line.startswith("[error]") and "PermissionError" in line for line in lines)
    assert len(erp_entry._TICKET_WARNINGS) == 1
    result = erp_entry.finish({"voucher_no": "PUR-2026-000001", "form_closed": True})
    assert result["warnings"] == erp_entry._TICKET_WARNINGS


def test_line_amount_check(erp):
    """A4：保存前金额勾稽（纯计算，不碰窗口）。"""
    erp_entry, _book, _lines = erp
    entry = {"amount_before_tax": "1,000.00"}
    ok = erp_entry.check_line_amounts([{"quantity": "4", "unit_price": "250"}], entry)
    assert ok[0] == "ok"
    bad = erp_entry.check_line_amounts([{"quantity": "4", "unit_price": "200"}], entry)
    assert bad[0] == "mismatch" and "≠" in bad[1]
    assert erp_entry.check_line_amounts([{"quantity": None, "unit_price": "250"}], entry)[0] == "unknown"
    assert erp_entry.check_line_amounts(None, entry)[0] == "unknown"
    # 3 行单价各差 0.004 的四舍五入误差 → 仍算一致
    rows = [{"quantity": "1", "unit_price": "333.333"}] * 3
    assert erp_entry.check_line_amounts(rows, entry)[0] == "ok"


def test_missing_config_is_visible_to_caller(erp, monkeypatch):
    erp_entry, _book, lines = erp
    monkeypatch.delenv("QUICKDICE_REFERENCE_ROOT")
    assert erp_entry.append_reference_supplier(_entry("344444444444443"), "L04444") == "failed"
    assert erp_entry._TICKET_WARNINGS and lines[-1].startswith("[error]")

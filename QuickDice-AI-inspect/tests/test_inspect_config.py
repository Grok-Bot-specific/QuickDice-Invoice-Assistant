"""检票：录票项目缺失、公司编号、人工核定值、主窗口冒烟（P1 / P2）。"""
from __future__ import annotations

import sqlite3

import pytest

from quickdice_inspect.bridge import QuickDiceBridge
from quickdice_inspect.config import InspectConfig
from quickdice_inspect.erp_inspector import ErpInspector
from quickdice_inspect.expected import apply_expected_overrides, apply_reporting_dates
from quickdice_inspect.models import InvoiceExpected


def test_missing_project_does_not_crash(tmp_path):
    b = QuickDiceBridge(tmp_path / "不存在")
    assert b.load_entry_data() == {} and b.company_ids() == [] and b.ensure_importable() is False
    b.import_module = lambda _n: None
    res = ErpInspector(InspectConfig(), b).inspect_one(InvoiceExpected(pdf_path="x.pdf", voucher_no="PUR-2026-000001"))
    assert res.overall_status == "失败" and "erp_entry" in res.error


def test_company_id_is_not_hardcoded(tmp_path, monkeypatch):
    (tmp_path / "data").mkdir()
    con = sqlite3.connect(tmp_path / "data" / "quickdice.sqlite3")
    con.execute("CREATE TABLE companies(id INTEGER)")
    con.execute("INSERT INTO companies VALUES (7)")
    con.commit()
    con.close()
    b = QuickDiceBridge(tmp_path)
    b.import_module = lambda _n: None
    monkeypatch.delenv("QUICKDICE_COMPANY_ID", raising=False)
    assert b.default_company_id() == "7"
    monkeypatch.setenv("QUICKDICE_COMPANY_ID", "9")
    assert b.default_company_id() == "9"


@pytest.mark.parametrize("inv,voucher", [("2026-11-05", "2026-11-05"), ("2026-10-30", "2026-11-01")])
def test_reporting_month_rule(inv, voucher):
    assert apply_reporting_dates(inv, "2026-11", "monthly") == (voucher, inv, voucher, inv, inv)


def test_override_only_touches_its_own_voucher():
    e = InvoiceExpected(pdf_path="x.pdf", voucher_no="PUR-2026-020103", invoice_no="C53113126", invoice_date="2025-09-10")
    cfg = InspectConfig(target_month="2026-10")
    assert apply_expected_overrides(e, cfg, {"PUR-2026-000001": {"invoice_no": "X"}}) == [] and e.invoice_no == "C53113126"
    apply_expected_overrides(e, cfg, {"PUR-2026-020103": {"invoice_no": "CS31131126", "invoice_date": "2026-09-10"}})
    assert (e.invoice_no, e.voucher_date, e.due_date) == ("CS31131126", "2026-10-01", "2026-09-10")


def test_override_lines_money_and_supplier():
    """2026-12-08：人工核定可以盖掉 AI 读错的整张票（020574 读成 6 件、Total 394）。"""
    e = InvoiceExpected(pdf_path="x.pdf", voucher_no="PUR-2026-020574", supplier_vat="373994919400003",
                        vat_total="77.48", grand_total="394.00")
    ov = {"PUR-2026-020574": {
        "supplier_vat": "373194919400003",
        "lines": [{"item_code": "MTRL-06509", "description": "Presence", "qty": "9", "unit_price": "57.3911"}],
        "vat_total": "77.48", "grand_total": "594.00",
    }}
    changes = apply_expected_overrides(e, InspectConfig(target_month="2026-11"), ov)
    assert e.supplier_vat == e.supplier_details.supplier_vat == "373194919400003"
    assert len(e.lines) == 1 and e.lines[0].amount == "516.52" and e.lines[0].discount == "0"
    assert e.lines[0].stock_group == "Material" and e.grand_total == "594.00"
    assert any("明细" in c for c in changes) and e.recognized and e.lines_overridden


def test_overridden_lines_compare_qty_and_price():
    """2026-12-08：020573 票面 54×56.60，ERP 1×3056.40，金额描述都一样，核定后必须判不一致去重传。"""
    from quickdice_inspect.comparator import compare_invoice
    from quickdice_inspect.models import ErpSnapshot, LineItemData
    cfg = InspectConfig(target_month="2026-11")
    erp_line = LineItemData(row_no=1, item_code="QD020573-01", description="Equipment rental",
                            qty="1", unit_price="3056.4", amount="3056.40")
    exp = InvoiceExpected(pdf_path="x.pdf", voucher_no="PUR-2026-020573", amount_total="3056.40",
                          lines=[LineItemData(row_no=1, item_code="SERV-02649", description="Equipment Rental",
                                              qty="54", unit_price="56.60", amount="3056.40")])
    snap = ErpSnapshot(voucher_no="PUR-2026-020573", lines=[erp_line], amount_total="3056.40")

    def line_check(e):
        return next(c for c in compare_invoice(e, snap, cfg) if c.key == "line_items")

    assert line_check(exp).status.name == "MATCH"          # AI 读的明细：不严比数量
    exp.lines_overridden = True
    item = line_check(exp)
    assert item.status.name != "MATCH" and item.fixable and "数量/单价" in item.detail


def test_main_window_smoke(tmp_path):
    from quickdice_inspect.app import main
    assert main(["--config-dir", str(tmp_path), "--smoke-test"]) == 0


# ---------------------------------------------------------------- 客户首次安装：全部空白
def test_first_run_is_blank(tmp_path, monkeypatch):
    """2026-12-03 用户要求：客户首装时路径、前缀、账号都是空的，不带开发电脑上的任何值。"""
    from PySide6.QtWidgets import QApplication, QComboBox, QLineEdit
    from quickdice_inspect.config import load_config
    from quickdice_inspect.ui import window

    QApplication.instance() or QApplication([])
    cfg = load_config(tmp_path)
    cfg_texts = [k for k, v in vars(cfg).items() if isinstance(v, str) and v and k not in ("reporting_period", "mode")]
    assert cfg_texts == []
    win = window.InspectMainWindow(config_dir=tmp_path)
    filled = [w.text() for w in win.findChildren(QLineEdit) if w.text() and not isinstance(w.parent(), QComboBox)]
    hints = [w.placeholderText() for w in win.findChildren(QLineEdit) if ":\\" in w.placeholderText() or ":/" in w.placeholderText()]
    assert filled == [] and hints == []
    win.close()
    # 留空也能正常工作：自动用程序自己的 output、同一文件夹里的录票程序
    assert cfg.resolved_output_dir().name == "output" and cfg.resolved_reuse_project().name == "QuickDice-AI-Project"


def test_blank_prefix_never_guesses_the_year():
    from quickdice_inspect.voucher_parser import parse_invoice_filename
    assert parse_invoice_filename("012356=1011=INV-1").voucher_no == ""
    assert parse_invoice_filename("035659 INV-3").voucher_no == ""
    assert parse_invoice_filename("035659 INV-3", "PUR-2027").voucher_no == "PUR-2027-035659"
    assert parse_invoice_filename("PUR-2027-012356=1011=INV-1").voucher_no == "PUR-2027-012356"


def test_erp_password_is_never_stored_as_plain_text(tmp_path):
    """ERP 密码加密保存；旧配置里的明文读到就换成加密的，值不变。"""
    import json
    from quickdice_inspect.config import config_file, load_config, save_config, InspectConfig
    f = config_file(tmp_path)
    save_config(InspectConfig(erp_password="假密码abc"), tmp_path)
    assert "假密码abc" not in f.read_text(encoding="utf-8") and load_config(tmp_path).erp_password == "假密码abc"
    f.write_text(json.dumps({"erp_password": "old-plain", "target_month": "2026-11"}), encoding="utf-8")
    cfg = load_config(tmp_path)
    assert (cfg.erp_password, cfg.target_month) == ("old-plain", "2026-11")
    assert "old-plain" not in f.read_text(encoding="utf-8") and load_config(tmp_path).erp_password == "old-plain"


def test_wrong_screen_blocks_start(tmp_path, monkeypatch):
    """屏幕分辨率 / 缩放不对会点错按钮：提示并且不开工。"""
    from types import SimpleNamespace
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QTableWidgetItem
    from quickdice_inspect.ui import window
    QApplication.instance() or QApplication([])
    win = window.InspectMainWindow(config_dir=tmp_path)
    shown = []
    monkeypatch.setattr(window.QuickDiceBridge, "screen_problem", lambda _s: "缩放 100%，请改成 125%")
    monkeypatch.setattr(window.QMessageBox, "warning", lambda _p, title, text: shown.append(text))
    monkeypatch.setattr(window, "InspectWorker", lambda *_a: (_ for _ in ()).throw(AssertionError("不该开工")))
    win._items = [SimpleNamespace(voucher_no="PUR-2026-000001", filename="a.pdf")]
    win.tbl_invoices.setRowCount(1)
    item = QTableWidgetItem()
    item.setCheckState(Qt.CheckState.Checked)
    win.tbl_invoices.setItem(0, 0, item)
    win._on_start()
    assert shown == ["缩放 100%，请改成 125%"]
    win.close()


def test_restart_erp_never_opens_our_launcher(tmp_path):
    """重启 ERP 只用 ERP 自己的入口，不按名字猜（启动器名字里也有 QuickDice，用户还可能改名）。"""
    import pythoncom
    from win32com.shell import shell
    from quickdice_inspect.network_guard import erp_shortcuts

    def link(name, target):
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(b"")
        pythoncom.CoInitialize()
        k = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink)
        k.SetPath(str(target))
        k.QueryInterface(pythoncom.IID_IPersistFile).Save(str(tmp_path / name), 0)
    link("QuickDice ERP 自动化助手.lnk", tmp_path / "app" / "QuickDice ERP 自动化助手.exe")
    assert erp_shortcuts([tmp_path]) == []
    link("公司系统.lnk", tmp_path / "erp" / "ERP.exe")
    (tmp_path / "QuickDice ERP Solutions.appref-ms").write_text("x")
    assert [p.name for p in erp_shortcuts([tmp_path])] == ["QuickDice ERP Solutions.appref-ms", "公司系统.lnk"]


def test_register_month_follows_setting():
    from quickdice_inspect.network_guard import target_month_range
    assert target_month_range("2026-11") == ("01-11-2026", "30-11-2026")
    assert target_month_range("2028-02") == ("01-02-2028", "29-02-2028")
    assert target_month_range("")[0].startswith("01-")


def test_image_pdf_keeps_pages_and_original(tmp_path):
    import pymupdf
    from types import SimpleNamespace
    from quickdice_inspect.erp_inspector import ErpInspector
    src = tmp_path / "a.pdf"
    with pymupdf.open() as d:
        d.new_page(); d.new_page()
        d.save(src)
    before = src.read_bytes()
    fake = SimpleNamespace(cfg=SimpleNamespace(resolved_output_dir=lambda: tmp_path / "out"))
    out = ErpInspector._image_pdf(fake, str(src))
    with pymupdf.open(out) as d:
        assert len(d) == 2 and d[0].get_images()
    assert src.read_bytes() == before and out != str(src)

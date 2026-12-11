import os
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
import subprocess
import sys
import time

import pytest

from erp_fakes import make_payload
from quickdice.erp.adapter import PywinautoErpAdapter
from quickdice.erp.models import ErpLine
from quickdice.erp.selectors import ErpSelectors, Selector


pytestmark = pytest.mark.skipif(
    os.environ.get("QUICKDICE_RUN_ERP_UI_TESTS") != "1",
    reason="set QUICKDICE_RUN_ERP_UI_TESTS=1 on a Windows desktop to run UIA checks",
)


def test_fake_erp_uia_fill_and_readback(tmp_path):
    from pywinauto import Desktop

    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ)
    env.pop("QT_QPA_PLATFORM", None)
    process = subprocess.Popen([sys.executable, str(root / "scripts" / "fake_erp_app.py")],
                               cwd=root, env=env)
    try:
        desktop = Desktop(backend="uia")
        for _ in range(30):
            try:
                desktop.window(title="QuickDice ERP Pilot Test Window").wait("exists ready", timeout=1)
                break
            except Exception:
                time.sleep(0.5)
        else:
            raise AssertionError("fake ERP window did not appear")
        prefix = "QApplication.QuickDiceERPTestWindow.QWidget."
        edit = lambda name: Selector(auto_id=prefix + name, control_type="Edit")
        selectors = ErpSelectors(
            verified=True,
            window_title="QuickDice ERP Pilot Test Window",
            company=edit("company"),
            supplier=edit("supplier"),
            supplier_vat=edit("supplier_vat"),
            invoice_no=edit("invoice_no"),
            invoice_date=edit("invoice_date"),
            supply_date=edit("supply_date"),
            voucher_date=edit("voucher_date"),
            effective_date=edit("effective_date"),
            due_date=edit("due_date"),
            currency=edit("currency"),
            amount_before_tax=edit("amount_before_tax"),
            vat_amount=edit("vat_amount"),
            invoice_total=edit("invoice_total"),
            purchase_account=edit("purchase_account"),
            cost_center=edit("cost_center"),
            item_grid=Selector(auto_id=prefix + "items", control_type="Table"),
            import_items=Selector(auto_id=prefix + "import_items", control_type="Button"),
            attach_pdf=Selector(auto_id=prefix + "attach_pdf", control_type="Button"),
            save=Selector(auto_id=prefix + "save", control_type="Button"),
            close=Selector(title="Close", control_type="Button"),
            voucher_no=Selector(auto_id=prefix + "voucher_no", control_type="Text"),
            register_search=Selector(),
            date_format="%Y-%m-%d",
        )
        adapter = PywinautoErpAdapter(selectors, test_company=True, test_mode=True)
        payload = make_payload(tmp_path)
        adapter.connect("TEST COMPANY")
        adapter.fill_header(payload)
        readback = adapter.read_back()
        assert readback.header["supplier"] == "ACME SUPPLIER"
        assert readback.header["invoice_no"] == "INV-1"
        assert readback.header["currency"] == "SAR"
        assert readback.header["invoice_total"] == "115.00"
        assert readback.lines[0]["code"] == "SKU-1"
        assert readback.lines[0]["description"] == "TEST ITEM"
        assert readback.lines[0]["quantity"] == "2"
        assert readback.lines[0]["unit_price"] == "50.00"
    finally:
        process.terminate()
        process.wait(timeout=5)


def test_fake_erp_uia_inventory_paste(tmp_path):
    from pywinauto import Desktop
    import win32api

    try:
        win32api.SetCursorPos(win32api.GetCursorPos())
    except Exception:
        pytest.skip("desktop input unavailable in this session")

    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ)
    env.pop("QT_QPA_PLATFORM", None)
    process = subprocess.Popen([sys.executable, str(root / "scripts" / "fake_erp_app.py")],
                               cwd=root, env=env)
    try:
        desktop = Desktop(backend="uia")
        window = desktop.window(title="QuickDice ERP Pilot Test Window")
        for _ in range(30):
            try:
                window.wait("exists ready", timeout=1)
                break
            except Exception:
                time.sleep(0.5)
        else:
            raise AssertionError("fake ERP window did not appear")
        main = "QApplication.QuickDiceERPTestWindow.QWidget."
        dialog = "QApplication.FakeInventoryDialog."
        selectors = ErpSelectors(
            verified=True,
            window_title="QuickDice ERP Pilot Test Window",
            company=Selector(auto_id=main + "company", control_type="Edit"),
            import_items=Selector(auto_id=main + "import_items", control_type="Button"),
            import_menu_item=Selector(title="Upload Items from Excel", control_type="MenuItem"),
            inventory_window="Inventory List to Upload",
            stock_group=Selector(auto_id=dialog + "stock_group", control_type="Edit"),
            paste_from_excel=Selector(title="Paste from Excel", control_type="Button"),
            inventory_grid=Selector(auto_id=dialog + "inventory_grid", control_type="Table"),
            inventory_back=Selector(title="Back", control_type="Button"),
        )
        adapter = PywinautoErpAdapter(selectors, test_company=True)
        line = ErpLine(
            row=1, description="608.2RSC3", code="SMS-8257", code_source="printed",
            unit="PCS", quantity=Decimal("40"), unit_price=Decimal("2"),
            stock_group="Equipments Spare Parts", uom=1,
        )
        payload = replace(make_payload(tmp_path), lines=(line,))
        adapter.import_items(payload)
        seen = window.child_window(auto_id=main + "last_import", control_type="Text").window_text()
        assert seen == "SMS-8257|40|2"
    finally:
        process.terminate()
        process.wait(timeout=5)

import os
from decimal import Decimal
from pathlib import Path
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication

from quickdice.erp.inventory import build_inventory_tsv
from quickdice.erp.models import ErpLine

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))


def test_fake_inventory_paste_maps_template_columns():
    import fake_erp_app

    app = QApplication.instance() or QApplication([])
    line = ErpLine(
        row=1,
        description="608.2RSC3",
        code="SMS-8257",
        code_source="printed",
        unit="PCS",
        quantity=Decimal("40"),
        unit_price=Decimal("2"),
        stock_group="Equipments Spare Parts",
        uom=1,
    )
    app.clipboard().setText(build_inventory_tsv([line]))
    dialog = fake_erp_app.FakeInventoryDialog()
    try:
        dialog._paste()
        assert dialog.grid.rowCount() == 1
        assert dialog.grid.item(0, 0).text() == "1"
        assert dialog.grid.item(0, 1).text() == "SMS-8257"
        assert dialog.grid.item(0, 2).text() == "608.2RSC3"
        assert dialog.grid.item(0, 3).text() == "1"
        assert dialog.grid.item(0, 4).text() == "40"
        assert dialog.grid.item(0, 5).text() == "2"
        assert dialog.grid.item(0, 6).text() == ""
        dialog.push_action.trigger()
        assert dialog.pushed == [["SMS-8257", "40", "2"]]
    finally:
        dialog.close()

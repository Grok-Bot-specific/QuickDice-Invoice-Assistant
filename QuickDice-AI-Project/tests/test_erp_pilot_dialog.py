import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication


def test_erp_pilot_dialog_builds_its_table():
    from quickdice.ui.erp_pilot import ErpPilotDialog

    app = QApplication.instance() or QApplication([])
    dialog = ErpPilotDialog()
    try:
        assert dialog.table.columnCount() == 3
        dialog._done([("window", "ok", "QuickDice")], "")
        assert dialog.table.rowCount() == 1
        assert "找到 1 项" in dialog.status.text()
    finally:
        dialog.close()

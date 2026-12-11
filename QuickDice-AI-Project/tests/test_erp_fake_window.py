import importlib.util
from pathlib import Path

from PySide6.QtWidgets import QApplication


def test_fake_erp_window_builds_with_stable_control_names():
    path = Path(__file__).resolve().parents[1] / "scripts" / "fake_erp_app.py"
    spec = importlib.util.spec_from_file_location("fake_erp_app", path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    app = QApplication.instance() or QApplication([])
    window = module.FakeErpWindow()
    try:
        assert window.edits["invoice_no"].objectName() == "invoice_no"
        assert window.save_button.objectName() == "save"
        assert window.voucher.objectName() == "voucher_no"
        window.save_button.click()
        assert window.voucher.text() == "FAKE-0001"
    finally:
        window.close()

"""Capture this application's own widgets at two sizes for local visual QA."""
from pathlib import Path
import sys

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "src"))
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from quickdice.storage import Store
from quickdice.ui.window import MainWindow
from quickdice.ui.style import STYLE

application = QApplication([])
application.setStyleSheet(STYLE)
window = MainWindow(Store(root / "outputs/qa-data/quickdice.sqlite3"), root / "outputs/qa-data/demo")
window._demo()
window.show()
QTest.mouseClick(window.scan_button, Qt.MouseButton.LeftButton)
while window.thread:
    application.processEvents()
    QTest.qWait(25)
QTest.mouseClick(window.run_button, Qt.MouseButton.LeftButton)
while window.thread:
    application.processEvents()
    QTest.qWait(25)
qa = root / "docs/qa"
qa.mkdir(parents=True, exist_ok=True)
window.resize(1340, 900)
for index, name in enumerate(["dashboard", "folders", "dates", "excel", "stock", "exceptions", "logs"]):
    window.nav.setCurrentRow(index)
    application.processEvents()
    window.grab().save(str(qa / f"gui-{index + 1}-{name}.png"))
window.resize(1050, 720)
for index in [0, 2, 4]:
    window.nav.setCurrentRow(index)
    application.processEvents()
    window.grab().save(str(qa / f"gui-small-{index + 1}.png"))
window.close()
print("Seven pages and compact window captures saved. Synthetic data only.")

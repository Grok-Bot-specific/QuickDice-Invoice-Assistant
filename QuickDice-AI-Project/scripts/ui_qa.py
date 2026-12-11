"""Native Qt captures and layout measurements. No Windows display-setting changes."""
import argparse
import json
from pathlib import Path
import sys
import time

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "src"))
parser = argparse.ArgumentParser()
parser.add_argument("--width", type=int, default=1920)
parser.add_argument("--height", type=int, default=1080)
parser.add_argument("--label", default="prototype")
parser.add_argument("--pages", default="0,4")
args = parser.parse_args()

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from quickdice.storage import Store
from quickdice.ui.window import MainWindow
from quickdice.ui.style import STYLE

application = QApplication([])
application.setStyle("Fusion")
application.setStyleSheet(STYLE)
data = root / "outputs" / "ui-phase15" / args.label
constructed=time.perf_counter()
window = MainWindow(Store(data / "quickdice.sqlite3"), data / "demo")
construction_ms=round((time.perf_counter()-constructed)*1000,2)
errors = []
window._error = errors.append
window._demo()
window.show()
application.processEvents()
dpr = window.devicePixelRatioF()
window.resize(round((args.width-16)/dpr), round((args.height-64)/dpr))
application.processEvents()

def wait_job():
    deadline = time.monotonic() + 30
    while window.thread and time.monotonic() < deadline:
        application.processEvents()
        QTest.qWait(20)
    if window.thread:
        raise RuntimeError("GUI worker timeout")

QTest.mouseClick(window.scan_button, Qt.MouseButton.LeftButton)
wait_job()
window.inject_error.setCurrentIndex(window.inject_error.findData("SAVE_UNCLEAR"))
QTest.mouseClick(window.run_button, Qt.MouseButton.LeftButton)
wait_job()
window.toast.hide()
destination = root / "docs/phase1.5" / args.label
destination.mkdir(parents=True, exist_ok=True)
names = ["dashboard", "folders", "dates", "excel", "stock", "exceptions", "logs"]
report = {"platform": application.platformName(), "device_pixel_ratio": dpr,
          "window_construction_ms":construction_ms,
          "requested_display_pixels": [args.width, args.height], "logical_client_size": [window.width(), window.height()],
          "errors": errors, "pages": []}
for index in [int(i) for i in args.pages.split(",")]:
    started=time.perf_counter()
    window.nav.setCurrentRow(index)
    application.processEvents()
    switch_ms=round((time.perf_counter()-started)*1000,2)
    QTest.qWait(240)
    window.toast.hide()
    if index == 5 and window.issues_table.rowCount():
        window.issues_table.selectRow(0)
    if index == 6 and window.logs_table.rowCount():
        window.logs_table.selectRow(0)
        window.log_detail_toggle.setChecked(True)
    scroll = window.pages.widget(index)
    entry = {"page": names[index], "client_physical_pixels": [round(window.width()*dpr), round(window.height()*dpr)],
             "page_switch_ms":switch_ms,
             "page_width": window.page_widgets[index].width(), "viewport_width": scroll.viewport().width(),
             "horizontal_overflow": window.page_widgets[index].width() > scroll.viewport().width()+1,
             "vertical_scroll_available": scroll.verticalScrollBar().maximum() > 0}
    filename = f"{index+1:02d}-{names[index]}.png"
    window.grab().save(str(destination / filename))
    if scroll.verticalScrollBar().maximum()>0:
        scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
        application.processEvents()
        window.grab().save(str(destination/f"{index+1:02d}-{names[index]}-continued.png"))
        scroll.verticalScrollBar().setValue(0)
    if index==5:
        window.error_tabs.setCurrentIndex(1)
        application.processEvents()
        window.grab().save(str(destination/"06-exception-policies.png"))
        window.error_tabs.setCurrentIndex(0)
    entry["screenshot"] = filename
    report["pages"].append(entry)
window.close()
(destination / "layout-report.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
print(json.dumps(report,ensure_ascii=False,indent=2))
raise SystemExit(1 if errors or any(p["horizontal_overflow"] for p in report["pages"]) else 0)

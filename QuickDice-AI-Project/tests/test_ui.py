"""Real Qt widgets and QThread event loop, without touching any other app."""
import time
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
import pytest

from quickdice.ui.style import STYLE
from quickdice.ui.window import MainWindow


@pytest.fixture(scope="module")
def qt_app():
    application = QApplication.instance() or QApplication([])
    # Other GUI suites share this QApplication; avoid repolishing every retained
    # test widget when the identical application stylesheet is already installed.
    if application.styleSheet() != STYLE:
        application.setStyleSheet(STYLE)
    return application


def wait_job(window, app):
    deadline = time.monotonic() + 30
    while window.thread is not None and time.monotonic() < deadline:
        app.processEvents()
        QTest.qWait(20)
    assert window.thread is None, "GUI worker did not finish"


def test_four_pages_company_switch_and_auto_save(qt_app, store, tmp_path):
    window = MainWindow(store, tmp_path / "demo")
    window._error = lambda message: pytest.fail(message)
    window.show()
    assert window.pages.count() == 4
    for index in range(4):
        window.nav.setCurrentRow(index)
        assert window.pages.currentIndex() == index
    assert window.date_preview.isHidden()   # 日期预览已从客户界面移除
    window.company_box.setEditText("COMPANY A")
    window._activate_company()
    company_a = window.company_id
    for key in window.path_inputs:
        directory=tmp_path/key;directory.mkdir();window.path_inputs[key].setText(str(directory))
    window._persist_paths()
    for _ in range(200):
        qt_app.processEvents();QTest.qWait(10)
        if window.folder_setup.matches():break
    assert window.folder_setup.matches()
    window.company_box.setEditText("COMPANY B")
    window._activate_company()
    assert window.company_id != company_a
    assert window.path_inputs["invoice_root"].text() == ""
    window.company_box.setEditText("COMPANY A")
    window._activate_company()
    assert window.path_inputs["invoice_root"].text() == str(tmp_path/'invoice_root')
    window.resize(1050, 720)
    qt_app.processEvents()
    assert window.nav.isVisible()
    window.close()


def test_gui_demo_scan_run_and_config_disabled_while_running(qt_app, store, tmp_path):
    window = MainWindow(store, tmp_path / "demo")
    window._error = lambda message: pytest.fail(message)
    window.show()
    window.dashboard_advanced.setChecked(True)
    QTest.mouseClick(window.demo_button, Qt.MouseButton.LeftButton)
    QTest.mouseClick(window.scan_button, Qt.MouseButton.LeftButton)
    assert not window.company_box.isEnabled()
    wait_job(window, qt_app)
    assert window.queue.rowCount() == 3
    window.inject_error.setCurrentIndex(window.inject_error.findData("SQL_CONNECTION"))
    QTest.mouseClick(window.run_button, Qt.MouseButton.LeftButton)
    wait_job(window, qt_app)
    assert window.kpis[2].text() == "3"
    assert window.company_box.isEnabled()
    window.queue.selectRow(0)
    assert '"simulated": true' in window.task_detail.toPlainText()
    assert sum(t["retries"] for t in store.tasks(window.company_id)) == 1
    window.close()

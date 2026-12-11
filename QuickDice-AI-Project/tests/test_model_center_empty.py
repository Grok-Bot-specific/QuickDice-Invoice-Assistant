"""模型页平台栏：全新安装还没建公司时要有提示，建公司后列出平台（2026-12-11 用户反馈平台栏空白）。"""
import pytest
from PySide6.QtWidgets import QApplication, QLabel, QFrame

from quickdice.storage import Store
from quickdice.ui.window import MainWindow


def _grid_widgets(center):
    grid = center.card_grid
    return [grid.itemAt(i).widget() for i in range(grid.count()) if grid.itemAt(i).widget()]


@pytest.fixture
def fresh(tmp_path):
    app = QApplication.instance() or QApplication([])
    win = MainWindow(Store(tmp_path / "app.sqlite3"))
    win.show()
    app.processEvents()
    yield app, win
    win.close()
    app.processEvents()


def test_no_company_shows_hint_instead_of_blank(fresh):
    _, win = fresh
    assert win.company_id is None
    widgets = _grid_widgets(win.model_center)
    assert len(widgets) == 1
    assert isinstance(widgets[0], QLabel) and "配置" in widgets[0].text()


def test_platform_cards_appear_after_company_created(fresh):
    app, win = fresh
    win.company_box.setEditText("SYNTHETIC EMPTY-STATE CO")
    win._activate_company()
    app.processEvents()
    widgets = _grid_widgets(win.model_center)
    assert widgets and all(w.objectName() == "platformCard" for w in widgets)
    assert all(isinstance(w, QFrame) for w in widgets)

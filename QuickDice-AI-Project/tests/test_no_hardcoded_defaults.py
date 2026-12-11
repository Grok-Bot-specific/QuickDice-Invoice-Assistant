"""去写死（4.3）：公司编号、识别目录自动推导；界面里新存的 API Key 优先于旧 D 盘位置的。不读真实凭据。"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import pytest

from quickdice import fast_batch, paths
from quickdice.relocation import OLD_ROOT

SUITE = paths.PROJECT_ROOT.parent
SOURCES = [paths.PROJECT_ROOT / "src", paths.PROJECT_ROOT / "scripts",
           SUITE / "QuickDice-AI-inspect" / "src", SUITE / "QuickDice-AI is released" / "src"]


def _db(folder: Path, rows):
    con = sqlite3.connect(folder / "quickdice.sqlite3")
    con.execute("CREATE TABLE companies(id INTEGER, updated_at TEXT)")
    con.executemany("INSERT INTO companies VALUES (?,?)", rows)
    con.commit()
    con.close()


def test_company_id_explicit_env_then_database(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "DATA_DIR", tmp_path)
    monkeypatch.delenv("QUICKDICE_COMPANY_ID", raising=False)
    assert paths.current_company_id() == ""                       # 没有数据库：不瞎猜
    _db(tmp_path, [(5, "2026-01-01"), (8, "2026-12-01")])
    assert paths.current_company_id() == "8"                      # 多个账套：最近改过配置的那个
    monkeypatch.setenv("QUICKDICE_COMPANY_ID", "5")
    assert paths.current_company_id() == "5"
    assert paths.current_company_id(3) == "3"


def test_extraction_dir_sits_next_to_suite(monkeypatch):
    monkeypatch.delenv("QUICKDICE_EXTRACTION_DIR", raising=False)
    assert paths.default_extraction_dir() == paths.PROJECT_ROOT.parents[1] / "QuickDiceOutput"
    monkeypatch.setenv("QUICKDICE_EXTRACTION_DIR", "X:/else")
    assert paths.default_extraction_dir() == Path("X:/else")


@pytest.mark.parametrize("stored,want", [({"new": "N", "old": "O"}, "N"), ({"old": "O"}, "O"), ({}, None)])
def test_key_saved_in_ui_wins_over_legacy_location(tmp_path, monkeypatch, stored, want):
    legacy = str(OLD_ROOT / "data")

    class Vault:
        def __init__(self, ws):
            self.ws = str(ws)

        def get(self, _company, _profile):
            return stored.get("old") if self.ws == legacy else stored.get("new") if self.ws == str(tmp_path) else None
    monkeypatch.setattr(fast_batch, "WindowsVault", Vault)
    monkeypatch.setattr(paths, "DATA_DIR", tmp_path)
    assert fast_batch.ProjectVault(tmp_path).get("2", "gemini") == want


def test_other_workspaces_never_read_legacy_keys(tmp_path, monkeypatch):
    """别的数据目录（例如测试用的临时目录）不能拿到旧 D 盘的真实 Key。"""
    seen = []
    monkeypatch.setattr(fast_batch, "WindowsVault", lambda ws: seen.append(str(ws)) or type("V", (), {"get": lambda *_a: None})())
    fast_batch.ProjectVault(tmp_path).get("2", "gemini")
    assert str(OLD_ROOT / "data") not in seen


def test_no_project_drive_path_or_company_id_in_code():
    """代码里不许再出现写死的 QuickDice 盘符路径、公司编号和公司 VAT（注释、说明文字除外）。"""
    pat = re.compile(r"""["'][A-Za-z]:[\\/]+QuickDice|\bCOMPANY(?:_ID)?\s*=\s*["']?\d|company_id[^=\n]*=\s*["']\d|["']3\d{13}3["']""")
    bad = []
    for root in SOURCES:
        for f in root.rglob("*.py") if root.is_dir() else []:
            # relocation.py 的旧地址是「老记录搬家对照」，删了就找不到老文件，唯一例外
            if "_archive" in f.parts or f.name == "relocation.py":
                continue
            for i, line in enumerate(f.read_text(encoding="utf-8-sig").splitlines(), 1):
                if pat.search(line.split("#")[0]):
                    bad.append(f"{f.name}:{i} {line.strip()[:80]}")
    assert not bad, "\n".join(bad)


# ---------------------------------------------------------------- 客户首次安装：全部空白
@pytest.fixture
def first_run(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from quickdice.storage import Store
    from quickdice.ui.window import MainWindow
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(paths, "DATA_DIR", tmp_path)
    monkeypatch.delenv("QUICKDICE_COMPANY_ID", raising=False)
    monkeypatch.delenv("QUICKDICE_COMPANY_VAT", raising=False)
    win = MainWindow(Store(tmp_path / "quickdice.sqlite3"), tmp_path / "demo")
    yield win
    win.close()


def test_first_run_shows_no_company_path_or_model(first_run):
    """2026-12-03 用户要求：客户首装时公司、路径、模型都是空的。"""
    win = first_run
    assert win.company_box.count() == 0 and win.company_box.currentText() == ""
    assert [e.text() for e in win.path_inputs.values()] == ["", "", ""] and win.template_input.text() == ""
    assert win.company_vat_input.text() == "" and not win.company_vat_input.isEnabled()
    from PySide6.QtWidgets import QComboBox
    assert not [c.currentText() for c in win.findChildren(QComboBox) if "gemini" in c.currentText().lower() or "deepseek" in c.currentText().lower()]
    assert paths.current_company_vat() == ""


def _open(win, name):
    win.company_box.setEditText(name)
    win._activate_company()


def test_company_vat_is_saved_per_company(first_run):
    win = first_run
    _open(win, "甲公司")
    win.company_vat_input.setText("300000000000003")
    win._persist_company_vat()
    assert paths.current_company_vat() == "300000000000003"
    _open(win, "乙公司")
    assert win.company_vat_input.text() == ""                       # 不串到另一家
    win._persist_company_vat()
    _open(win, "甲公司")
    assert win.company_vat_input.text() == "300000000000003"
    win._copy_company_config()
    assert win.company_vat_input.text() == ""                       # 复制配置也不带 VAT


# ---------------------------------------------------------------- 客户电脑也能开工
def test_selfcheck_finds_dms_drive_instead_of_fixed_letters():
    from quickdice.erp.selfcheck import dms_drives, local_drives
    mapped = {"Z": r"\\ABC\!QuickDiceDMS-Z", "Y": r"\\OTHER\!QuickDiceDMS-Y", "N": r"\\nas\photos"}
    missing = {k: v for k, v in mapped.items() if not Path(f"{k}:\\").exists()}
    if len(missing) == 3:                                             # 测试机上恰好没有这几个盘符
        assert dms_drives("Demo Company(ABC) QuickDice ERP", mapped) == ("Z",)   # 当前账套的断开也要查；别家的断开不管
        assert set(dms_drives("", mapped)) == {"Z", "Y"}                          # 认不出账套且都断开：全查，不放行
    assert dms_drives("Demo(ABC) QuickDice ERP", {}) == ()             # 没有附件网络盘的客户
    assert paths.DATA_DIR.drive[:1].upper() in local_drives()


@pytest.mark.parametrize("size,dpi,ok", [((1920, 1080), 120, True), ((2560, 1440), 120, False), ((1920, 1080), 96, False), ((1366, 768), 120, False)])
def test_screen_must_match_exactly(monkeypatch, size, dpi, ok):
    """大屏幕以前也能通过，但点击坐标全是错的。"""
    from types import SimpleNamespace
    from quickdice.erp import selfcheck
    monkeypatch.setattr(selfcheck, "_ensure_dpi_aware", lambda: None)
    monkeypatch.setattr(selfcheck, "primary_dpi", lambda: dpi)
    monkeypatch.setattr(selfcheck, "ctypes", SimpleNamespace(windll=SimpleNamespace(user32=SimpleNamespace(GetSystemMetrics=lambda i: size[i]))))
    assert (selfcheck.screen_problem() == "") is ok


def test_entry_list_hides_other_folders(first_run, tmp_path, monkeypatch):
    """列表只显示当前公司发票目录里的票（这段过滤以前一直报错被吞掉，从没生效）。"""
    from quickdice.ui import erp_entry_page
    win = first_run
    _open(win, "甲公司")
    root = tmp_path / "发票"
    root.mkdir()
    win.path_inputs["invoice_root"].setText(str(root))
    monkeypatch.setattr(erp_entry_page.entrydata, "load", lambda: {
        "A": {"source_pdf": str(root / "a.pdf"), "lines": []}, "B": {"source_pdf": r"X:\别家\b.pdf", "lines": []}})
    win.erp_entry.reload()
    assert list(win.erp_entry.rows) == ["A"]

"""R-117：无人值守（允许自动识别）时，录完直接改成已录文件名，不弹窗等人点。"""
from pathlib import Path
from types import SimpleNamespace

from quickdice.ui import erp_entry_page as page_mod
from quickdice.ui import rename_dialog


def _page(tmp_path, monkeypatch, unattended):
    src = tmp_path / "000088 2026-11-16.pdf"
    src.write_bytes(b"%PDF")
    dst = tmp_path / "PUR-2026-020544=1116=000088.pdf"
    monkeypatch.setattr(rename_dialog, "build_plan", lambda results, rows: [("000088", src, dst)])
    monkeypatch.setattr(page_mod, "atomic_write_text", lambda *a, **k: True, raising=False)
    import quickdice.paths as paths
    monkeypatch.setattr(paths, "DATA_DIR", tmp_path)
    monkeypatch.setattr(page_mod.entrydata, "load", lambda: {})
    monkeypatch.setattr(page_mod.entrydata, "DEFAULT_OUT", tmp_path / "ERP-ENTRY-DATA.json")
    shown, logs, renamed = [], [], []

    class FakeDialog:
        def __init__(self, plan, parent):
            shown.append(plan)
            self.renamed = self.declined = SimpleNamespace(connect=lambda *a: None)

        def show(self):
            pass

    monkeypatch.setattr(rename_dialog, "RenameDialog", FakeDialog)
    page = SimpleNamespace(
        window=SimpleNamespace(_current_config=lambda: SimpleNamespace(auto_authorize_recognition=unattended)),
        _pending_keys=[], rows={}, _log=logs.append, _renamed=renamed.append,
        _extract_unentered=lambda: False, rebuild=lambda: None)
    page_mod.ERPEntryPage._offer_rename(page) if hasattr(page_mod, "ERPEntryPage") else \
        next(c for c in vars(page_mod).values() if isinstance(c, type) and hasattr(c, "_offer_rename"))._offer_rename(page)
    return src, dst, shown, renamed


def test_unattended_renames_without_dialog(tmp_path, monkeypatch):
    src, dst, shown, renamed = _page(tmp_path, monkeypatch, True)
    assert dst.is_file() and not src.exists()
    assert not shown and renamed and "已改名" in renamed[0][0]


def test_attended_still_asks(tmp_path, monkeypatch):
    src, dst, shown, renamed = _page(tmp_path, monkeypatch, False)
    assert src.is_file() and shown and not renamed

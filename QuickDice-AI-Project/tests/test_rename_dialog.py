"""录完改名弹窗（2026-11-22 用户要求）：文件名格式、改名清单、确认 / 收起 / 关闭三种处理。"""
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication

from quickdice.ui.rename_dialog import RenameDialog, apply_plan, build_plan, entered_name


def test_entered_name_matches_user_convention():
    assert entered_name("PUR-2026-019893", "2026-10-26", "00777") == "PUR-2026-019893=1026=00777.pdf"
    assert entered_name("PUR-2026-019895", "2026-10-17", "2026/33077") == "PUR-2026-019895=1017=2026-33077.pdf"


def _setup(tmp_path):
    inv = tmp_path / "inv"
    (inv / "corrected").mkdir(parents=True)
    src = inv / "00777 2026-10-26.pdf"
    src.write_bytes(b"%PDF")
    (inv / "corrected" / src.name).write_bytes(b"%PDF copy")
    rows = {"00777": {"source_pdf": str(inv / "corrected" / src.name), "invoice_date": "2026-10-26"},
            "X": {"source_pdf": str(inv / "x.pdf"), "invoice_date": "2026-10-01"}}
    results = [{"invoice": "00777", "ok": True, "voucher_no": "PUR-2026-019893"},
               {"invoice": "X", "ok": False, "voucher_no": ""}]
    return inv, src, rows, results


def test_plan_only_successful_and_uses_original(tmp_path):
    inv, src, rows, results = _setup(tmp_path)
    plan = build_plan(results, rows)
    assert [(k, s.name, d.name) for k, s, d in plan] == [("00777", src.name, "PUR-2026-019893=1026=00777.pdf")]
    lines = apply_plan(plan)
    assert (inv / "PUR-2026-019893=1026=00777.pdf").exists() and not src.exists()
    assert not (inv / "corrected" / src.name).exists()          # 转正副本一并删掉
    assert "已改名" in lines[0]


def test_dialog_confirm_collapse_and_close(tmp_path):
    app = QApplication.instance() or QApplication([])
    inv, src, rows, results = _setup(tmp_path)
    # 核实后更改：收起，不改名，不算关闭
    dialog = RenameDialog(build_plan(results, rows))
    declined, renamed = [], []
    dialog.declined.connect(lambda: declined.append(1))
    dialog.renamed.connect(renamed.append)
    dialog.show()
    dialog.collapse()
    assert dialog.isVisible() and dialog.mini.isVisible() and not dialog.full.isVisible()
    assert src.exists() and not declined
    dialog.confirm()                                           # 小条上「已核实，确认更改」
    assert renamed and not src.exists() and not declined
    # 关闭 = 不改名
    src2 = inv / "00888 2026-10-27.pdf"
    src2.write_bytes(b"%PDF")
    rows2 = {"00888": {"source_pdf": str(src2), "invoice_date": "2026-10-27"}}
    dialog2 = RenameDialog(build_plan([{"invoice": "00888", "ok": True, "voucher_no": "PUR-2026-1"}], rows2))
    closed = []
    dialog2.declined.connect(lambda: closed.append(1))
    dialog2.show()
    dialog2.reject()
    assert closed and src2.exists()
    app.processEvents()

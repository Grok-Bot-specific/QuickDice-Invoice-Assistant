"""R-96：ERP 报「上传成功」但明细空白 → 重新上传直到传进去，不整批停、不跳过（用户 2026-12-05）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import erp_entry as e  # noqa: E402

LINE = {"code": "A1", "description": "Cement bag", "unit": "BAG", "quantity": "2", "unit_price": "10"}
ENTRY = {"invoice_no": "T1", "lines": [LINE]}
GOOD = [{"row": 1, "code": "A1", "description": "Cement bag", "unit": "BAG", "quantity": "2", "unit_price": "10"}]


def _setup(monkeypatch, empty_reads):
    """前 empty_reads 次读明细都是空白，之后读到正确的 1 行。"""
    state = {"reads": 0, "uploads": [], "logs": []}

    def read_ai(form, invoice="", expected=None):
        state["reads"] += 1
        return None if state["reads"] <= empty_reads else list(GOOD)

    def rebuild(form, entry, attempt=1, variant=True, clear_voucher=True, bad_rows=None):
        state["uploads"].append((attempt, variant, clear_voucher))
        return form

    monkeypatch.setattr(e, "read_lines_by_ai", read_ai)
    monkeypatch.setattr(e, "read_form_lines", lambda form: None)
    monkeypatch.setattr(e, "detail_grid_empty", lambda: True)
    monkeypatch.setattr(e, "activate", lambda *a, **k: None)
    monkeypatch.setattr(e, "rebuild_lines", rebuild)
    monkeypatch.setattr(e.time, "sleep", lambda s: None)
    monkeypatch.setattr(e, "log", lambda msg: state["logs"].append(msg))
    return state


def test_empty_upload_reuploads_until_lines_appear(monkeypatch):
    state = _setup(monkeypatch, empty_reads=4)          # 前 4 次空白（超过原来 3 轮上限）
    form, ok, detail = e.verify_uploaded_lines("F", ENTRY, rows=[])
    assert ok, detail
    # 进来时已空白 1 次 + 读到 4 次空白 = 重传 5 次，都按原 Code、不清空（R-112：换微扰 Code 实测无用）
    assert len(state["uploads"]) == 5
    assert all(not variant and not clear for _, variant, clear in state["uploads"])
    assert e._VERIFIED_ROWS == GOOD


def test_empty_upload_gives_up_only_after_budget(monkeypatch):
    state = _setup(monkeypatch, empty_reads=99)
    form, ok, detail = e.verify_uploaded_lines("F", ENTRY, rows=[])
    assert not ok
    assert len(state["uploads"]) == e.EMPTY_UPLOAD_RETRIES
    assert "仍没传进去" in detail


def test_upload_no_response_stops_after_two_stuck_inventories(monkeypatch):
    """R-112：SINV-DM-2026-24810 点 Upload 后 Inventory 一直不关，重传 6 次都一样、耗 30+ 分钟。"""
    state = _setup(monkeypatch, empty_reads=99)

    def stuck(form, entry, attempt=1, variant=True, clear_voucher=True, bad_rows=None):
        state["uploads"].append(attempt)
        raise RuntimeError("重建失败：Inventory 窗口无法关闭")

    monkeypatch.setattr(e, "rebuild_lines", stuck)
    monkeypatch.setattr(e, "clear_blockers", lambda *a, **k: 0)
    monkeypatch.setattr(e, "find", lambda title: "F")
    monkeypatch.setattr(e, "grid_really_empty", lambda *a, **k: True)
    form, ok, detail = e.verify_uploaded_lines("F", ENTRY, rows=[])
    assert not ok
    assert len(state["uploads"]) == 2
    assert "上传无响应" in detail


def test_grid_really_empty_needs_two_looks(monkeypatch):
    looks = iter([True, False])
    monkeypatch.setattr(e, "detail_grid_empty", lambda: next(looks))
    monkeypatch.setattr(e.time, "sleep", lambda s: None)
    assert e.grid_really_empty("x") is False             # 第二眼有内容：ERP 刷新慢，不算空白
    monkeypatch.setattr(e, "detail_grid_empty", lambda: None)
    assert e.grid_really_empty("x") is False             # 判断不了：不重传（追加上传会翻倍）

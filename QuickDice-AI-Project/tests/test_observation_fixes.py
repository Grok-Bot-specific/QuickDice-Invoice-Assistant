"""2026-11-22 全流程观察中发现、按用户规则修的点（离线，不碰 ERP 窗口、不调模型）。"""
from pathlib import Path
import sys

import pytest

from quickdice.erp.entrydata import _apply_dates

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))


def test_dates_same_month_all_five_equal_invoice_date():
    # R-52：同月 → 五个日期全等于发票日期，不采用票面另印的供货日期
    out = _apply_dates({"invoice_date": "2026-10-13", "supply_date": "2026-10-15"}, "月报", "2026-10")
    assert out == {"voucher_date": "2026-10-13", "supply_date": "2026-10-13",
                   "effective_date": "2026-10-13", "due_date": "2026-10-13"}


def test_dates_earlier_month_voucher_and_supply_on_target_first():
    out = _apply_dates({"invoice_date": "2026-09-20", "supply_date": "2026-09-18"}, "月报", "2026-10")
    assert out["voucher_date"] == out["supply_date"] == "2026-10-01"
    assert out["effective_date"] == out["due_date"] == "2026-09-20"


RULES = [{"name": "Goods", "enabled": 0, "replacement": "Material", "start_code": "MTRL-04478"},
         {"name": "Material", "enabled": 1, "replacement": "", "start_code": ""}]


def _goods(n):
    return [{"code": "", "stock_group": "Goods"} for _ in range(n)]


def test_codes_never_go_below_issued_high_water(tmp_path):
    from quickdice.erp import entrydata
    state = tmp_path / "gs-code-state.json"
    # 规则起始 04478 是应用上次发号时的起点（没回写）：已发到 4666 → 取较大者，不往回发（2026-11-22 撞号原因）
    state.write_text('{"2:Goods": {"start": "MTRL-04478", "next": 4666}}', encoding="utf-8")
    lines = entrydata._assign_codes(_goods(2), RULES, state_path=state, company_id=2, invoice="A")
    assert [l["code"] for l in lines] == ["MTRL-04666", "MTRL-04667"]
    assert all(l["code_generated"] and l["code_group"] == "Goods" for l in lines)
    assert entrydata.next_codes_for(RULES, 2, state) == {"Goods": "MTRL-04668"}


def _rules(start):
    return [{"name": "Goods", "enabled": 0, "replacement": "Material", "start_code": start},
            {"name": "Material", "enabled": 1, "replacement": "", "start_code": ""}]


def test_user_edited_start_code_wins(tmp_path):
    # 用户 2026-11-23：一切以发票编码规则为准。规则值既不是应用的起点也不是回写值 = 用户改过
    from quickdice.erp import entrydata
    state = tmp_path / "gs-code-state.json"
    state.write_text('{"2:Goods": {"start": "MTRL-04666", "next": 4725}}', encoding="utf-8")
    assert entrydata.next_codes_for(_rules("MTRL-04755"), 2, state) == {}          # 不回写覆盖
    lines = entrydata._assign_codes(_goods(1), _rules("MTRL-04755"), state_path=state, company_id=2, invoice="A")
    assert lines[0]["code"] == "MTRL-04755"
    # 用户调低（SERV-02331 < 应用记录 2337）同样以规则为准
    state.write_text('{"2:Goods": {"start": "MTRL-04330", "next": 4337}}', encoding="utf-8")
    lines = entrydata._assign_codes(_goods(1), _rules("MTRL-04331"), state_path=state, company_id=2, invoice="B")
    assert lines[0]["code"] == "MTRL-04331"


def test_pending_codes_below_user_floor_are_reissued(tmp_path):
    from quickdice.erp import entrydata
    state = tmp_path / "gs-code-state.json"
    state.write_text('{"2:Goods": {"start": "MTRL-04666", "next": 4725}}', encoding="utf-8")
    entrydata.save_code_registry(2, {"MTRL-04555": {"invoice": "P", "status": "issued"},
                                     "MTRL-04666": {"invoice": "Q", "status": "issued"}}, state)
    rules = _rules("MTRL-04755")
    p = entrydata._assign_codes(_goods(1), rules, state_path=state, company_id=2, invoice="P", reuse=["MTRL-04555"])
    q = entrydata._assign_codes(_goods(1), rules, state_path=state, company_id=2, invoice="Q", reuse=["MTRL-04666"])
    # 第二张票时计数已重置，仍不能沿用低于用户起点的旧号
    assert [p[0]["code"], q[0]["code"]] == ["MTRL-04755", "MTRL-04756"]
    # 之后回写的值被认作应用自己的，不再当成用户改过；高于 floor 的号照常沿用
    assert entrydata.next_codes_for(_rules("MTRL-04755"), 2, state) == {"Goods": "MTRL-04757"}
    again = entrydata._assign_codes(_goods(1), _rules("MTRL-04757"), state_path=state, company_id=2,
                                    invoice="P", reuse=["MTRL-04755"])
    assert again[0]["code"] == "MTRL-04755"


def test_duplicate_code_is_discarded_and_reissued(tmp_path):
    from quickdice.erp import entrydata
    state = tmp_path / "gs-code-state.json"
    entrydata.save_code_registry(2, {"MTRL-04478": {"invoice": "X", "status": "issued"},
                                     "MTRL-04479": {"invoice": "X", "status": "issued"}}, state)
    lines = entrydata._assign_codes(_goods(1), RULES, state_path=state, company_id=2, invoice="B")
    assert lines[0]["code"] == "MTRL-04480"                   # 重复的号丢掉，往后发
    # 沿用上次的号：属于别的票就丢掉重发；属于本票就照用
    reused = entrydata._assign_codes(_goods(1), RULES, state_path=state, company_id=2,
                                     invoice="B", reuse=["MTRL-04478"])
    assert reused[0]["code"] == "MTRL-04481"
    mine = entrydata._assign_codes(_goods(1), RULES, state_path=state, company_id=2,
                                   invoice="B", reuse=["MTRL-04480"])
    assert mine[0]["code"] == "MTRL-04480"


def test_reuse_only_rule_shaped_codes(tmp_path):
    from quickdice.erp import entrydata
    state = tmp_path / "gs-code-state.json"
    # 上次误填的非规则号（M12-01）不沿用，按规则重新发
    lines = entrydata._assign_codes(_goods(2), RULES, state_path=state, company_id=2,
                                    invoice="D", reuse=["M12-01", "MTRL-04500"])
    assert lines[0]["code"].startswith("MTRL-") and lines[0]["code"] != "M12-01"
    assert lines[1]["code"] == "MTRL-04500"


def test_reissue_marks_old_code_discarded(tmp_path):
    from quickdice.erp import entrydata
    state = tmp_path / "gs-code-state.json"
    first = entrydata._assign_codes(_goods(1), RULES, state_path=state, company_id=2, invoice="C")[0]["code"]
    new = entrydata.reissue_code(first, "Goods", "C", RULES, 2, state)
    assert new and new != first
    reg = entrydata.load_code_registry(2, state)
    assert reg[first]["status"] == "discarded" and reg[new]["invoice"] == "C"


def test_unit_inference_is_chunked(monkeypatch):
    from quickdice.erp import units
    calls = []

    def fake(lines, model, company, profile):
        calls.append(len(lines))
        return ["PCS"] * len(lines)

    monkeypatch.setattr(units, "_infer_chunk", fake)
    result = units.infer([{"description": f"item {i}"} for i in range(59)], company="2")
    assert calls == [20, 20, 19] and result == ["PCS"] * 59


@pytest.fixture
def erp(monkeypatch):
    pytest.importorskip("pywinauto")
    import erp_entry
    monkeypatch.setattr(erp_entry, "log", lambda *_: None)
    monkeypatch.setattr(erp_entry, "stamp", lambda *a, **k: None)
    monkeypatch.setattr(erp_entry, "_wheel", lambda *a, **k: None)
    return erp_entry


def _rows(a, b):
    return [{"row": n, "code": f"C{n}", "description": f"D{n}", "quantity": 1, "unit_price": 1} for n in range(a, b + 1)]


def test_scrolled_reading_merges_pages(erp, monkeypatch):
    pages = iter([_rows(1, 13), _rows(7, 19), _rows(14, 26), _rows(27, 30), _rows(27, 30)])
    monkeypatch.setattr(erp, "_read_lines_by_ai_once", lambda *a, **k: next(pages))
    rows = erp.read_lines_by_ai(object(), "INV", expected=30)
    assert [r["row"] for r in rows] == list(range(1, 31))


def test_scrolled_reading_fills_gap_by_scrolling_back(erp, monkeypatch):
    # 滚过头：第 2 屏从 #20 开始，缺 14~19 → 回滚补读
    pages = iter([_rows(1, 13), _rows(20, 32), _rows(10, 22), _rows(30, 40)])
    monkeypatch.setattr(erp, "_read_lines_by_ai_once", lambda *a, **k: next(pages))
    rows = erp.read_lines_by_ai(object(), "INV", expected=40)
    assert [r["row"] for r in rows] == list(range(1, 41))


def test_small_invoice_reads_one_screen(erp, monkeypatch):
    monkeypatch.setattr(erp, "_read_lines_by_ai_once", lambda *a, **k: _rows(1, 3))
    assert len(erp.read_lines_by_ai(object(), "INV", expected=3)) == 3


def test_clear_lines_requires_zero_rows(erp, monkeypatch):
    # R-53：读不到（None）不算清空，超时抛错、调用方不会重传
    monkeypatch.setattr(erp, "activate", lambda *a, **k: None)
    monkeypatch.setattr(erp.keys, "right_click", lambda *a, **k: None)
    monkeypatch.setattr(erp.keys, "click", lambda *a, **k: None)
    monkeypatch.setattr(erp, "drain_dialogs", lambda *a, **k: [])          # 没见到成功弹窗
    monkeypatch.setattr(erp, "handle_dialogs", lambda *a, **k: None)
    monkeypatch.setattr(erp, "read_form_lines", lambda *a, **k: None)
    clock = iter(range(0, 1000, 10))
    monkeypatch.setattr(erp.time, "time", lambda: next(clock))
    monkeypatch.setattr(erp.time, "sleep", lambda *_: None)
    with pytest.raises(RuntimeError, match="清空明细未确认"):
        erp.delete_all_line_items(object())
    monkeypatch.setattr(erp, "read_form_lines", lambda *a, **k: [])
    assert erp.delete_all_line_items(object()) is None


def test_clear_lines_trusts_erp_success_popup(erp, monkeypatch):
    # 2026-11-22 实测 000095：ERP 已弹「Deleted Successfully」，读明细超时不应再判失败
    monkeypatch.setattr(erp, "activate", lambda *a, **k: None)
    monkeypatch.setattr(erp.keys, "right_click", lambda *a, **k: None)
    monkeypatch.setattr(erp.keys, "click", lambda *a, **k: None)
    monkeypatch.setattr(erp.time, "sleep", lambda *_: None)
    popups = iter([["You are about to delete All Purchase Voucher Line Items."],
                   ["VAT Purchase Line Items Deleted Successfully,"]] + [[]] * 20)
    monkeypatch.setattr(erp, "drain_dialogs", lambda *a, **k: next(popups))
    monkeypatch.setattr(erp, "read_form_lines", lambda *a, **k: None)      # 读不到 = 按弹窗为准
    assert erp.delete_all_line_items(object()) is None
    popups2 = iter([["VAT Purchase Line Items Deleted Successfully,"]] + [[]] * 20)
    monkeypatch.setattr(erp, "drain_dialogs", lambda *a, **k: next(popups2))
    monkeypatch.setattr(erp, "read_form_lines", lambda *a, **k: [{"row": 1}])   # 确实还有行 = 失败
    with pytest.raises(RuntimeError, match="仍读到 1 行"):
        erp.delete_all_line_items(object())


def test_yellow_detection_threshold(erp):
    assert erp._is_yellow((255, 215, 0)) and erp._is_yellow((250, 230, 120))
    assert not erp._is_yellow((240, 240, 240)) and not erp._is_yellow((0, 120, 215)) and not erp._is_yellow(None)


# ---- 2026-11-23 用户规定：上传失败弹窗常是假失败；卡住先清后台弹窗 ----

def test_upload_fail_popup_is_not_final(erp, monkeypatch):
    # 先弹网络错误（点掉），稍后又弹成功 → 判成功，不判死
    seq = iter([["Network error: upload failed"], [], ["Stock List has been Updated ... Successfully."]])
    monkeypatch.setattr(erp, "drain_dialogs", lambda step: next(seq, []))
    monkeypatch.setattr(erp, "find_any_dialog", lambda: None)
    monkeypatch.setattr(erp.time, "sleep", lambda s: None)
    ok, seen = erp.wait_upload_result("上传凭证", seconds=5, grace=5)
    assert ok and seen and "Network" in seen[0]


def test_upload_fail_popup_shortens_wait(erp, monkeypatch):
    # 只有失败弹窗、没有成功框：按 grace 结束等待，交给调用方读明细核实
    clock = {"t": 0.0}
    monkeypatch.setattr(erp.time, "time", lambda: clock["t"])
    def sleep(s):
        clock["t"] += s
    monkeypatch.setattr(erp.time, "sleep", sleep)
    seq = iter([["Upload Failed"]])
    monkeypatch.setattr(erp, "drain_dialogs", lambda step: next(seq, []))
    monkeypatch.setattr(erp, "find_any_dialog", lambda: None)
    ok, seen = erp.wait_upload_result("上传凭证", seconds=60, grace=3)
    assert not ok and seen == ["Upload Failed"]
    assert clock["t"] < 10


def test_clear_blockers_skips_when_form_enabled(erp, monkeypatch):
    class Form:
        handle = 1
    monkeypatch.setattr(erp, "drain_dialogs", lambda step: ["VAT Purchase Details updated Successfully."])
    monkeypatch.setattr(erp.user32, "IsWindowEnabled", lambda h: True, raising=False)
    monkeypatch.setattr(erp, "windows", lambda: (_ for _ in ()).throw(AssertionError("不该枚举")))
    assert erp.clear_blockers("附件", Form()) == 1


def test_scrolled_reading_retries_when_wheel_stalls(erp, monkeypatch):
    """2026-12-09 26091272：第 4 屏后滚轮失灵、同一屏读两次 → 补滚重读，不能当成到底。"""
    monkeypatch.setattr(erp.time, "sleep", lambda *_: None)
    monkeypatch.setattr(erp.user32, "SetCursorPos", lambda *_: None)
    pages = iter([_rows(1, 13), _rows(11, 23), _rows(11, 23), _rows(21, 33), _rows(31, 40)])
    monkeypatch.setattr(erp, "_read_lines_by_ai_once", lambda *a, **k: next(pages))
    rows = erp.read_lines_by_ai(object(), "INV", expected=40)
    assert [r["row"] for r in rows] == list(range(1, 41))


def test_scrolled_reading_gives_up_after_two_retries(erp, monkeypatch):
    """补滚 2 次仍无新行才算到底，交给行数校验（R-82）去判，不会无限滚。"""
    monkeypatch.setattr(erp.time, "sleep", lambda *_: None)
    monkeypatch.setattr(erp.user32, "SetCursorPos", lambda *_: None)
    pages = iter([_rows(1, 13), _rows(11, 23), _rows(11, 23), _rows(11, 23), _rows(11, 23)])
    monkeypatch.setattr(erp, "_read_lines_by_ai_once", lambda *a, **k: next(pages))
    rows = erp.read_lines_by_ai(object(), "INV", expected=40)
    assert [r["row"] for r in rows] == list(range(1, 24))

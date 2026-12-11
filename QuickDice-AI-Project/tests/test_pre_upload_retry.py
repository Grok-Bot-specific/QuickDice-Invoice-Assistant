"""R-103：上传前失败（卡顿 / 弹窗 / 前台被抢）原票重录，不跳票（用户 2026-12-06，通宵无人值守）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import batch_entry as b  # noqa: E402
import erp_entry as e  # noqa: E402


def _setup(monkeypatch, uploaded=False, db_down=False):
    monkeypatch.setitem(e.STAGE, "uploaded", uploaded)
    monkeypatch.setattr(e, "database_down", lambda *a, **k: db_down)


def test_retry_when_not_uploaded(monkeypatch):
    _setup(monkeypatch)
    assert b.pre_upload_retry_reason(RuntimeError("窗口未切到前台"), 0) == ""
    assert b.pre_upload_retry_reason(RuntimeError("Stock Group 选择失败：期望 'Material'，框里是 'Goods2'"), 1) == ""


def test_no_retry_after_upload_or_budget_or_data_error(monkeypatch):
    _setup(monkeypatch, uploaded=True)
    assert "上传" in b.pre_upload_retry_reason(RuntimeError("x"), 0)
    _setup(monkeypatch)
    assert "重录 2 次" in b.pre_upload_retry_reason(RuntimeError("x"), len(b.PRE_UPLOAD_RETRY_WAITS))
    assert "数据" in b.pre_upload_retry_reason(RuntimeError("录入数据里的供应商代码 '01-Nov-2026' 不是 L 开头的代码"), 0)


def test_same_error_twice_stops(monkeypatch):
    _setup(monkeypatch)
    msg = "供应商代码 回读不一致：写入 'L02373'，读到 ''"
    assert b.pre_upload_retry_reason(RuntimeError(msg), 0, "") == ""
    assert "一模一样" in b.pre_upload_retry_reason(RuntimeError(msg), 1, msg)
    assert b.pre_upload_retry_reason(RuntimeError("窗口未切到前台"), 1, msg) == ""


def test_network_goes_to_database_flow(monkeypatch):
    _setup(monkeypatch, db_down=True)
    assert "数据库" in b.pre_upload_retry_reason(RuntimeError("生效日期 回读不一致"), 0)


def test_special_exceptions_pass_through():
    for cls in (e.SkipInvoice, e.NeedsHumanReview, e.StagingResidue, e.HumanTakeover):
        assert issubclass(cls, b.PASS_THROUGH)


def test_recover_for_retry_cleans_and_waits(monkeypatch):
    calls = []
    monkeypatch.setattr(e, "dismiss_close_app_confirm", lambda step, force=False: calls.append(("confirm", force)))
    monkeypatch.setattr(e, "clear_blockers", lambda step, form=None: calls.append("blockers"))
    monkeypatch.setattr(b, "cleanup", lambda: calls.append("cleanup") or True)
    monkeypatch.setattr(b.time, "sleep", lambda s: calls.append(("sleep", s)))
    monkeypatch.setitem(e.STAGE, "uploaded", True)
    b.recover_for_retry(30)
    assert calls == [("confirm", True), "blockers", "cleanup", ("sleep", 30)]
    assert e.STAGE["uploaded"] is False

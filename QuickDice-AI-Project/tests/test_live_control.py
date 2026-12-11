"""R-107 录票：暂停停键鼠、停止分上传前后处理、勾选实时生效（用户 2026-12-06）。"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import batch_entry as b  # noqa: E402
import erp_entry as e  # noqa: E402


@pytest.fixture
def flags(monkeypatch, tmp_path):
    monkeypatch.setattr(e, "PAUSE_FLAG", tmp_path / "erp-pause.flag")
    monkeypatch.setattr(b, "STOP_FLAG", tmp_path / "erp-stop.flag")
    monkeypatch.setattr(b, "SELECTION_FILE", tmp_path / "erp-selection.json")
    monkeypatch.setitem(e.STAGE, "uploaded", False)
    b._STOP.update({"acked": False, "paused_logged": False})
    return tmp_path


def test_stop_before_upload_raises(flags):
    b.STOP_FLAG.write_text("1")
    with pytest.raises(e.keys.StopRequested):
        b.entry_gate()


def test_stop_after_upload_lets_ticket_finish(flags):
    b.STOP_FLAG.write_text("1")
    e.STAGE["uploaded"] = True
    b.entry_gate()                                 # 不抛：这张保存完再停


def test_stop_acked_allows_cleanup_input(flags):
    b.STOP_FLAG.write_text("1")
    b._STOP["acked"] = True
    b.entry_gate()                                 # 清场要能动键鼠


def test_pause_waits_until_resumed(flags, monkeypatch):
    e.PAUSE_FLAG.write_text("1")
    ticks = []

    def sleep(s):
        ticks.append(s)
        if len(ticks) == 3:
            e.PAUSE_FLAG.unlink()
    monkeypatch.setattr(b.time, "sleep", sleep)
    b.entry_gate()
    assert len(ticks) == 3


def test_selection_only_for_gui_runs(flags, monkeypatch):
    b.SELECTION_FILE.write_text(json.dumps({"keys": ["A", "B"]}), "utf-8")
    monkeypatch.delenv("QUICKDICE_LIVE_SELECTION", raising=False)
    assert b.read_selection() is None              # 命令行跑批不读遗留文件
    monkeypatch.setenv("QUICKDICE_LIVE_SELECTION", "1")
    assert b.read_selection() == ["A", "B"]


def test_live_add_uses_same_checks(monkeypatch):
    monkeypatch.setattr(b, "unattended_skipped", lambda: {"S"})
    from quickdice.erp import ledger
    monkeypatch.setattr(ledger, "check", lambda k, vat, company=None: {"level": "exact" if k == "D" else "none"})
    data = {"OK": {}, "S": {}, "D": {}, "E": {"issue_details": [{"level": "error", "text": "文件名票号写错"}]}}
    assert b.live_add_reason("OK", data, "c") == ""
    assert "不再重录" in b.live_add_reason("S", data, "c")
    assert "重复" in b.live_add_reason("D", data, "c")
    assert "必须核对" in b.live_add_reason("E", data, "c")
    assert "没有" in b.live_add_reason("X", data, "c")

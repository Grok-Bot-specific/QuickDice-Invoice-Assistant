"""2026-12-07 凌晨实测（2341）：慢网下「Account Ledger Information Saved Successfully.」124s 后才弹，
原来当「保存被拦」抛错，原票重录又建了一次同名供应商。"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import erp_entry as e  # noqa: E402


def _setup(monkeypatch, texts, closes):
    seq = list(closes)
    clicks = []
    monkeypatch.setattr(e, "_EXISTING_LEDGER", {"code": ""})
    monkeypatch.setattr(e, "_wait_ledger_closed", lambda seconds=90: seq.pop(0))
    monkeypatch.setattr(e, "drain_dialogs", lambda step: texts if step == "供应商校验" else [])
    monkeypatch.setattr(e, "_click_ledger_button", lambda win, label: clicks.append(label) or True)
    monkeypatch.setattr(e, "log", lambda *a, **k: None)
    monkeypatch.setattr(e.time, "sleep", lambda s: None)
    return clicks


def test_late_saved_successfully_counts_as_saved(monkeypatch):
    _setup(monkeypatch, ["Account Ledger Information Saved Successfully."], [False, True])
    e._finish_ledger_save(object(), "مؤسسة التوقيع المميز")      # 不抛错 = 按建档成功继续


def test_saved_but_window_stuck_clicks_close(monkeypatch):
    clicks = _setup(monkeypatch, ["Account Ledger Information Saved Successfully."], [False, False])
    e._finish_ledger_save(object(), "x")
    assert clicks == ["Close"]


def test_real_block_still_raises(monkeypatch):
    _setup(monkeypatch, ["Please enter Postal Code"], [False])
    with pytest.raises(RuntimeError, match="保存被拦"):
        e._finish_ledger_save(object(), "x")

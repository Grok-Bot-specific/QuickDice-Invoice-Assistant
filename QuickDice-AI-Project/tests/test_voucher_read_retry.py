"""R-118：凭证号第一次读不到（ERP 后台刷新）时要重读，不能直接留空。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import erp_entry as e  # noqa: E402


def test_retries_until_voucher_appears(monkeypatch):
    calls = []

    def fake_edits(form):
        calls.append(1)
        return [] if len(calls) < 2 else [((0, 0), "PUR-2026-020556")]

    monkeypatch.setattr(e, "edits", fake_edits)
    monkeypatch.setattr(e.time, "sleep", lambda s: None)
    assert e.read_voucher_no(object()) == "PUR-2026-020556"
    assert len(calls) == 2


def test_gives_up_after_tries(monkeypatch):
    calls = []
    monkeypatch.setattr(e, "edits", lambda form: calls.append(1) or [])
    monkeypatch.setattr(e.time, "sleep", lambda s: None)
    assert e.read_voucher_no(object(), tries=3) == ""
    assert len(calls) == 3

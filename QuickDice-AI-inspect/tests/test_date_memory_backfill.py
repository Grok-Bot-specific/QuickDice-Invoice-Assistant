"""2026-12-06 实测：记忆跳过 Other Details 后保存前复核报「没读到改动前的生效日期」整票放弃（020404/020424/020441）。"""
from types import SimpleNamespace

from quickdice_inspect.erp_inspector import ErpInspector
from quickdice_inspect.models import CheckItem, CheckStatus


def _snap(**kw):
    base = dict(effective_date="", due_date="")
    base.update(kw)
    return SimpleNamespace(**base)


def test_backfill_from_matched_memory():
    snap = _snap()
    done = {
        "effective_date": CheckItem("effective_date", "生效", "2026-09-27", "27-Sep-2026", CheckStatus.MATCH),
        "due_date": CheckItem("due_date", "到期", "2026-09-27", "27-Sep-2026", CheckStatus.MATCH),
    }
    notes = ErpInspector._backfill_dates_from_memory(snap, done)
    assert snap.effective_date == "27-Sep-2026" and snap.due_date == "27-Sep-2026"
    assert len(notes) == 2


def test_fixed_memory_uses_fixed_value():
    snap = _snap()
    done = {"due_date": CheckItem("due_date", "到期", "2026-11-17", "17-Dec-2026", CheckStatus.FIXED, fixed_value="17-Nov-2026")}
    ErpInspector._backfill_dates_from_memory(snap, done)
    assert snap.due_date == "17-Nov-2026" and snap.effective_date == ""


def test_never_overwrites_read_value_or_uses_skipped():
    snap = _snap(effective_date="01-Nov-2026")
    done = {
        "effective_date": CheckItem("effective_date", "生效", "2026-09-27", "27-Sep-2026", CheckStatus.MATCH),
        "due_date": CheckItem("due_date", "到期", "", "", CheckStatus.SKIPPED),
    }
    assert ErpInspector._backfill_dates_from_memory(snap, done) == []
    assert snap.effective_date == "01-Nov-2026" and snap.due_date == ""


def test_no_memory():
    snap = _snap()
    assert ErpInspector._backfill_dates_from_memory(snap, None) == []
    assert ErpInspector._backfill_dates_from_memory(snap, {}) == []

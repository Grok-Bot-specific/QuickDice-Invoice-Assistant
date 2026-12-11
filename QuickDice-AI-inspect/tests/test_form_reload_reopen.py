"""测试表单打开时弹「未经处理的异常」框后先 Back 放弃再重开的机制。"""
from types import SimpleNamespace

from quickdice_inspect import erp_locator, network_guard
from quickdice_inspect.erp_locator import ErpVoucherLocator, LocateResult


def test_dismiss_erp_popups_sets_form_reload():
    erp = SimpleNamespace(
        FORM_RELOAD=False,
        dismiss_close_app_confirm=lambda: False,
        dismiss_exception_dialogs=lambda: True,
        drain_dialogs=lambda _tag: [],
    )
    handled = network_guard.dismiss_erp_popups(erp)
    assert any("异常框" in m for m in handled)
    assert erp.FORM_RELOAD is True


def test_open_voucher_reopens_when_exception_dialog_triggered(monkeypatch):
    erp = SimpleNamespace(FORM_RELOAD=False)
    logs: list[str] = []
    locator = ErpVoucherLocator(erp, log_fn=logs.append)

    attempts = {"n": 0}
    discards: list[object] = []

    def fake_once(voucher_no, wait_form_seconds=360.0):
        attempts["n"] += 1
        if attempts["n"] == 1:
            erp.FORM_RELOAD = True
            return LocateResult(True, voucher_no, "BROKEN_FORM", "ok1")
        return LocateResult(True, voucher_no, "GOOD_FORM", "ok2")

    monkeypatch.setattr(locator, "_open_voucher_once", fake_once)
    monkeypatch.setattr(erp_locator, "dismiss_erp_popups", lambda *_a, **_kw: [])
    monkeypatch.setattr(erp_locator, "discard_edit_form", lambda _erp, form, _log: discards.append(form) or True)
    monkeypatch.setattr(erp_locator.time, "sleep", lambda _s: None)

    res = locator.open_voucher("PUR-2026-020610", max_reopen=3)
    assert res.ok is True
    assert res.form_window == "GOOD_FORM"
    assert attempts["n"] == 2
    assert discards == ["BROKEN_FORM"]
    assert any("重开" in m for m in logs)


def test_open_voucher_fails_after_max_reopen_broken(monkeypatch):
    erp = SimpleNamespace(FORM_RELOAD=False)
    locator = ErpVoucherLocator(erp, log_fn=lambda _m: None)

    attempts = {"n": 0}
    discards: list[object] = []

    def fake_once(voucher_no, wait_form_seconds=360.0):
        attempts["n"] += 1
        erp.FORM_RELOAD = True
        return LocateResult(True, voucher_no, f"BROKEN_{attempts['n']}", "ok")

    monkeypatch.setattr(locator, "_open_voucher_once", fake_once)
    monkeypatch.setattr(erp_locator, "dismiss_erp_popups", lambda *_a, **_kw: [])
    monkeypatch.setattr(erp_locator, "discard_edit_form", lambda _erp, form, _log: discards.append(form) or True)
    monkeypatch.setattr(erp_locator.time, "sleep", lambda _s: None)

    res = locator.open_voucher("PUR-2026-020610", max_reopen=3)
    assert res.ok is False
    assert attempts["n"] == 3
    assert len(discards) == 3
    assert "连续 3 次" in res.message

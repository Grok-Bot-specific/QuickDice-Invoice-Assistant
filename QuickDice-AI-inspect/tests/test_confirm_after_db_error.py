"""2026-12-07 凌晨实测：Database Error 点掉后 ERP 才弹「Close the application?」，检查端没再查，后面 4 张全失败。"""
from types import SimpleNamespace

from quickdice_inspect import network_guard as ng


def test_confirm_checked_again_with_force_after_db_error(monkeypatch):
    calls = []

    def dismiss_close(step="", force=False):
        calls.append(force)
        return len(calls) == 2          # 第一次（错误框还在）没有确认框，第二次有

    erp = SimpleNamespace(dismiss_close_app_confirm=dismiss_close)
    monkeypatch.setattr(ng, "_force_dismiss_stuck_error_dialogs", lambda log_fn=None: ["已强制关闭后台弹窗：Database Error"])
    monkeypatch.setattr(ng.time, "sleep", lambda s: None)
    handled = ng.dismiss_erp_popups(erp, None)
    assert calls == [True, True]
    assert any("错误框之后" in h for h in handled)


def test_old_signature_still_works():
    assert ng._call_close_confirm(lambda: True) is True

"""R-98：录票提速第一批（用户 2026-12-06）——去掉重复核对，但发票号不能因此带空值保存。"""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import erp_entry as e  # noqa: E402

D = dt.date(2026, 11, 17)
PLAN = [(400, 114, D, "凭证日期", True), (400, 174, D, "发票日期", False), (400, 285, D, "供货日期", False)]
HEADER = ["Supplier Invoice No", "Voucher No", "PUR-2026-020387", "17-11-2026", "17-11-2026", "17-11-2026", "L07256"]


def test_short_invoice_needs_exact_block():
    # 发票号框是空的：20 碰巧包含在 2026 里、387 碰巧包含在凭证号里，都不能算填上
    assert not e._invoice_on_header(HEADER, "20")
    assert not e._invoice_on_header(HEADER, "387")
    assert e._invoice_on_header(HEADER + ["387"], "387")
    # 长票号 OCR 可能拆块，拼起来包含即可
    assert e._invoice_on_header(HEADER + ["INV-202611", "-00024"], "INV-202611-00024")


def test_header_missing_flags_empty_short_invoice():
    missing = e._header_missing(" ".join(HEADER), "20", "L07256", PLAN, tokens=HEADER)
    assert missing == ["发票号"]
    ok = e._header_missing(" ".join(HEADER + ["20"]), "20", "L07256", PLAN, tokens=HEADER + ["20"])
    assert ok == []


def test_verify_purchase_details_rewrites_invoice_then_trusts_readback(monkeypatch):
    shots = iter([HEADER, HEADER, HEADER])    # 只写不读后截图仍认不出短票号 → 走逐字回读，并以它为准，不报错
    calls = []
    monkeypatch.setattr(e, "_header_tokens", lambda: next(shots))
    monkeypatch.setattr(e, "activate", lambda *a, **k: None)
    monkeypatch.setattr(e.time, "sleep", lambda s: None)
    monkeypatch.setattr(e, "set_field", lambda *a, **k: calls.append((a[4], k.get("verify", True))) or a[3])
    monkeypatch.setattr(e, "log", lambda *a, **k: None)
    e.verify_purchase_details(object(), "20", "L07256", PLAN)
    assert calls == [("发票号", False), ("发票号", True)]


def test_invoice_cheap_rewrite_enough(monkeypatch):
    """R-102：只写不读之后截图认出了票号，就不再走逐字回读。"""
    shots = iter([HEADER, HEADER + ["20"], HEADER + ["20"]])
    calls = []
    monkeypatch.setattr(e, "_header_tokens", lambda: next(shots))
    monkeypatch.setattr(e, "activate", lambda *a, **k: None)
    monkeypatch.setattr(e.time, "sleep", lambda s: None)
    monkeypatch.setattr(e, "set_field", lambda *a, **k: calls.append(k.get("verify", True)) or a[3])
    monkeypatch.setattr(e, "log", lambda *a, **k: None)
    e.verify_purchase_details(object(), "20", "L07256", PLAN)
    assert calls == [False]


def test_confirm_screen_throttle(monkeypatch):
    """R-102：平时 60s 查一次屏幕；网络报错后 2 分钟内 15s；force 每次都查。"""
    seen = []
    monkeypatch.setattr(e, "_ocr_engine", lambda: seen.append(1) or None)
    now = [1000.0]
    monkeypatch.setattr(e.time, "time", lambda: now[0])
    e._CONFIRM_SCREEN.update({"at": 1000.0 - 20, "dialog_at": 0.0})
    e._close_confirm_on_screen("x")
    assert seen == []                                  # 20s 前查过、没有网络报错 → 不查
    e._CONFIRM_SCREEN["dialog_at"] = 1000.0 - 30
    e._close_confirm_on_screen("x")
    assert seen == [1]                                 # 刚有网络报错 → 15s 节流已过，查
    e._close_confirm_on_screen("x", force=True)
    assert seen == [1, 1]


# ---- R-100：Other Details 两个日期写完不逐个回读，截图按位置核对 ----
DATES = [(170, 111, "17-Nov-2026", "生效日期"), (420, 111, "17-Nov-2026", "到期日期")]


def test_other_dates_need_value_in_its_own_box():
    # 同一天的两个日期：只认出生效日期框里有，到期日期框（x 334~618）是空的 → 到期日期算缺
    only_eff = [("17-Nov-2026", 180, 111), ("Purchase Account:", 700, 100)]
    assert e.other_dates_missing(only_eff, [("生效日期", "17-Nov-2026"), ("到期日期", "17-Nov-2026")]) == ["到期日期"]
    both = only_eff + [("17-Nov-2026", 470, 112)]
    assert e.other_dates_missing(both, [("生效日期", "17-Nov-2026"), ("到期日期", "17-Nov-2026")]) == []


def test_verify_other_dates_rewrites_only_missing(monkeypatch):
    rewrites = []
    monkeypatch.setattr(e, "_other_date_tokens", lambda: [("17-Nov-2026", 180, 111), ("16-Nov-2026", 470, 111)])
    monkeypatch.setattr(e, "activate", lambda *a, **k: None)
    monkeypatch.setattr(e.time, "sleep", lambda s: None)
    monkeypatch.setattr(e, "log", lambda *a, **k: None)
    monkeypatch.setattr(e, "set_date", lambda *a, **k: rewrites.append(a[5]))
    e.verify_other_dates(object(), DATES)
    assert rewrites == ["到期日期"]


def test_verify_other_dates_falls_back_to_readback_without_ocr(monkeypatch):
    called = []
    monkeypatch.setattr(e, "_other_date_tokens", lambda: None)
    monkeypatch.setattr(e, "activate", lambda *a, **k: None)
    monkeypatch.setattr(e.time, "sleep", lambda s: None)
    monkeypatch.setattr(e, "verify_other_details", lambda form, dates, lookups: called.append(len(dates)))
    e.verify_other_dates(object(), DATES)
    assert called == [2]


# ---- R-101：分段计时只记数，不改返回值与异常 ----
def test_perf_wrapper_counts_and_passes_through():
    e._PERF.clear()
    f = e._timed("demo", lambda x: x + 1)
    assert f(1) == 2
    import pytest
    g = e._timed("boom", lambda: (_ for _ in ()).throw(ValueError("x")))
    with pytest.raises(ValueError):
        g()
    assert e._PERF["demo"][0] == 1 and e._PERF["boom"][0] == 1
    assert "demo 1次" in e.perf_summary()
    assert getattr(e.set_field, "_perf_wrapped", False)


# ---- R-105 已回退：顶层窗口标题必须照旧走 pywinauto window_text（发 WM_GETTEXT，等忙碌的 ERP 处理完）----
def test_windows_keep_blocking_title_read():
    """12-06 实测：改成不发消息的 GetWindowText 后，按轮询次数写的等待提前超时、打字比 ERP 快，
    供应商代码 3 张里重写 5 次、日期没写进去 3 次、1220325 上传后失败占号。不许再改回去。"""
    first = next(e.windows())
    assert isinstance(first, e.HwndWrapper)
    assert type(first).window_text is e.HwndWrapper.window_text      # 没被覆盖成 GetWindowText
    assert not hasattr(e, "_TopWindow")

"""UIA probe that must run inside the interactive desktop session."""
from __future__ import annotations

from dataclasses import dataclass

from .selectors import ErpSelectors, Selector

PROBE_FIELDS = (
    "company", "new_invoice", "supplier", "supplier_vat", "invoice_no", "invoice_date",
    "supply_date", "voucher_date", "effective_date", "due_date", "currency",
    "amount_before_tax", "vat_amount", "invoice_total", "purchase_account", "cost_center",
    "item_grid", "save", "close", "voucher_no",
)


@dataclass(frozen=True)
class ProbeRow:
    name: str
    status: str
    detail: str = ""


def _criteria(selector: Selector) -> dict:
    kwargs = {}
    if selector.title:
        kwargs["title"] = selector.title
    if selector.auto_id:
        kwargs["auto_id"] = selector.auto_id
    if selector.control_type:
        kwargs["control_type"] = selector.control_type
    return kwargs


def _find_window(desktop, pattern: str, timeout: float):
    try:
        window = desktop.window(title_re=pattern)
        window.wait("exists ready", timeout=timeout)
        return window, ""
    except Exception as exc:
        seen = []
        try:
            for candidate in desktop.windows():
                try:
                    title = candidate.window_text()
                except Exception:
                    continue
                if title:
                    seen.append(title)
                if "QuickDice ERP Solutions" in title:
                    return candidate, ""
        except Exception as scan_exc:
            return None, f"{exc} / 枚举失败: {scan_exc}"
        return None, f"{exc} · 顶层窗口: {seen[:5]}"


def probe_selectors(selectors: ErpSelectors, *, timeout: float = 4.0) -> list[ProbeRow]:
    from pywinauto import Desktop

    desktop = Desktop(backend="uia")
    window, error = _find_window(desktop, selectors.window_title, timeout)
    if window is None:
        return [ProbeRow("window", "missing", error)]
    rows = [ProbeRow("window", "ok", window.window_text())]
    for name in PROBE_FIELDS:
        selector = getattr(selectors, name)
        criteria = _criteria(selector)
        if not criteria:
            rows.append(ProbeRow(name, "empty", "未配置"))
            continue
        try:
            window.child_window(**criteria).wait("exists", timeout=timeout)
            rows.append(ProbeRow(name, "ok", str(criteria)))
        except Exception as exc:
            rows.append(ProbeRow(name, "missing", f"{criteria} · {exc}"))
    return rows

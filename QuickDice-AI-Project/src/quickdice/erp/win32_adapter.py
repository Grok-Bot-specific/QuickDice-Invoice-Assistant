"""Win32-backed QuickDice adapter.

The DevExpress UI does not expose a usable UIA tree, so fields are located by
screen coordinates from docs/phase2b/ERP-UI-MAP.md and verified through the
WindowsForms10 EDIT windows that the win32 backend can enumerate.
"""
from __future__ import annotations

from dataclasses import dataclass

MAIN_TITLE = r".+\(\w+\) ?QuickDice ERP Solutions"  # 任意公司名的 ERP 主窗口
FORM_TITLE = "VAT Purchase Edit Form"

# Screen coordinates captured on a maximized 1920-wide window (2026-10-31 doc
# cross-checked against a 2026-11-14 enumeration).
HEADER_FIELDS = {
    "invoice_no": (150, 174),
    "voucher_date": (400, 114),
    "invoice_date": (400, 174),
    "supply_date": (400, 284),
    "supplier": (660, 114),
}
DETAIL_FIELDS = {
    "effective_date": (120, 114),
    "due_date": (420, 114),
    "purchase_account": (750, 114),
    "cost_center": (750, 176),
}
BUTTONS = {
    "add_new": (956, 958),
    "back": (675, 986),
    "save": (116, 986),
    "print": (356, 986),
    "attach": (1163, 986),
}
MENUS = {
    "upload_items_from_excel": (190, 937),
    "attach_multiple_files": (1080, 937),
}
INVENTORY = {
    "stock_group": (200, 82),
    "paste_from_excel": (184, 986),
    "upload_items": (356, 986),
    "upload_to_voucher": (262, 938),
    "back": (47, 986),
}


@dataclass(frozen=True)
class FieldResult:
    name: str
    status: str
    value: str = ""
    detail: str = ""


def _desktop():
    from pywinauto import Desktop

    return Desktop(backend="win32")


def find_main():
    return _desktop().window(title_re=MAIN_TITLE)


def find_form():
    windows = _desktop().windows(title_re=FORM_TITLE)
    return windows[0] if windows else None


def window_edits(window):
    results = []
    for child in window.descendants():
        try:
            if ".EDIT." in child.class_name():
                results.append(child)
        except Exception:
            continue
    return results


def edit_at(window, point):
    x, y = point
    for edit in window_edits(window):
        try:
            rect = edit.rectangle()
        except Exception:
            continue
        if rect.left <= x <= rect.right and rect.top <= y <= rect.bottom:
            return edit
    return None


def read_fields(window, fields):
    rows = []
    for name, point in fields.items():
        edit = edit_at(window, point)
        if edit is None:
            rows.append(FieldResult(name, "missing", detail=str(point)))
        else:
            try:
                rows.append(FieldResult(name, "ok", edit.window_text().strip()))
            except Exception as exc:
                rows.append(FieldResult(name, "error", detail=str(exc)))
    return rows


def is_offscreen(window) -> bool:
    try:
        rect = window.rectangle()
    except Exception:
        return False
    return rect.left < -10000 or rect.top < -10000


def ensure_visible(window) -> bool:
    if not is_offscreen(window):
        return False
    try:
        window.restore()
    except Exception:
        try:
            window.maximize()
        except Exception:
            pass
    return True


def offset_for(window):
    rect = window.rectangle()
    if rect.left < -10000:
        return rect.left + 40000, rect.top + 40000
    return 0, 0


def edit_at_normalized(window, point):
    dx, dy = offset_for(window)
    x, y = point[0] - dx, point[1] - dy
    return edit_at(window, (x, y))


def set_field(window, point, value):
    edit = edit_at_normalized(window, point)
    if edit is None:
        raise RuntimeError(f"找不到输入框 {point}")
    edit.click_input()
    edit.type_keys("^a")
    edit.type_keys(str(value), with_spaces=True)
    edit.type_keys("{TAB}")
    return edit.window_text().strip()


def click_at(window, point):
    dx, dy = offset_for(window)
    x, y = point[0] + dx, point[1] + dy
    window.click_input(coords=(x, y))


def read_header(window):
    return {row.name: row.value for row in read_fields_visible(window, HEADER_FIELDS)}


def read_fields_visible(window, fields):
    rows = []
    for name, point in fields.items():
        edit = edit_at_normalized(window, point)
        if edit is None:
            rows.append(FieldResult(name, "missing", detail=str(point)))
            continue
        try:
            rows.append(FieldResult(name, "ok", edit.window_text().strip()))
        except Exception as exc:
            rows.append(FieldResult(name, "error", detail=str(exc)))
    return rows


PAGE_TABS = {
    "purchase": (124, 82),
    "other": (321, 82),
}


def switch_page(window, name):
    click_at_normalized(window, PAGE_TABS[name])


def click_at_normalized(window, point):
    click_at(window, point)



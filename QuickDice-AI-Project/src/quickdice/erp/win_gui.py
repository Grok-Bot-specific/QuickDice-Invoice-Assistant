"""Geometry-checked clicks for QuickDice.

Absolute screen coordinates are only valid while the ERP window is maximized at
its 1920x1030 layout. If the window is restored to a smaller size the same
coordinate lands on a different control (that is how Post to Ledgers was hit by
accident), so every click first maximizes the window, re-reads its rectangle and
anchors the target to the bottom-left corner instead of the screen.
"""
from __future__ import annotations

import ctypes
import time

FORBIDDEN = {"post_to_ledgers", "verify", "approve"}
NEEDS_CONFIRM = {"save", "save_close"}

# (dx from window left, dy above window bottom) measured on the maximized layout.
ANCHORS = {
    "add_new": (966, 72),
    "back": (685, 44),
    "save": (126, 44),
    "save_close": (244, 44),
    "print": (366, 44),
    "attach": (1173, 44),
    "post_to_ledgers": (1023, 44),
    "verify": (779, 44),
    "approve": (882, 44),
    "inventory_back": (57, 44),
    "paste_from_excel": (194, 44),
    "upload_items": (400, 44),
    "upload_to_voucher": (272, 35),
    "attach_files": (1090, 49),
    "upload_from_excel": (200, 49),
    "stock_group_arrow": (427, 949),
}

MIN_HEIGHT = 1000
MIN_WIDTH = 1800


class GeometryError(RuntimeError):
    pass


def _desktop():
    from pywinauto import Desktop

    return Desktop(backend="win32")


def window(title: str):
    return _desktop().window(title=title)


def maximize(win) -> tuple[int, int, int, int]:
    user32 = ctypes.windll.user32
    user32.ShowWindow(win.handle, 3)  # SW_MAXIMIZE
    user32.SetForegroundWindow(win.handle)
    time.sleep(0.8)
    rect = win.rectangle()
    if rect.width() < MIN_WIDTH or rect.height() < MIN_HEIGHT:
        raise GeometryError(
            f"窗口未最大化（{rect.width()}x{rect.height()}），坐标不可信，已停止点击"
        )
    if user32.GetForegroundWindow() != win.handle:
        raise GeometryError("窗口未处于前台，已停止点击")
    return rect.left, rect.top, rect.right, rect.bottom


def target(rect, name: str) -> tuple[int, int]:
    if name in FORBIDDEN:
        raise GeometryError(f"{name} 是禁用操作，需要单独确认")
    if name not in ANCHORS:
        raise GeometryError(f"未知控件 {name}")
    dx, dy = ANCHORS[name]
    left, _top, _right, bottom = rect
    if _right - left < MIN_WIDTH or bottom - _top < MIN_HEIGHT:
        raise GeometryError(
            f"窗口尺寸 {_right - left}x{bottom - _top} 小于预期，坐标不可信"
        )
    x, y = left + dx, bottom - dy
    if x > _right - 8 or y < _top + 8:
        raise GeometryError(f"{name} 目标点越界（{x},{y}），窗口尺寸异常")
    return x, y


def click(win, name: str, *, wait: float = 0.9) -> tuple[int, int]:
    rect = maximize(win)
    x, y = target(rect, name)
    if name in NEEDS_CONFIRM:
        raise GeometryError(f"{name} 需要调用 click_confirmed")
    user32 = ctypes.windll.user32
    user32.SetCursorPos(x, y)
    time.sleep(0.2)
    user32.mouse_event(0x0002, 0, 0, 0, 0)
    user32.mouse_event(0x0004, 0, 0, 0, 0)
    time.sleep(wait)
    return x, y


def click_confirmed(win, name: str, *, wait: float = 1.2) -> tuple[int, int]:
    """Save actions that the operator approved for this specific voucher."""
    if name not in NEEDS_CONFIRM:
        raise GeometryError(f"{name} 不是需要确认的操作")
    rect = maximize(win)
    x, y = target(rect, name)
    user32 = ctypes.windll.user32
    user32.SetCursorPos(x, y)
    time.sleep(0.2)
    user32.mouse_event(0x0002, 0, 0, 0, 0)
    user32.mouse_event(0x0004, 0, 0, 0, 0)
    time.sleep(wait)
    return x, y


def click_raw(x: int, y: int, *, wait: float = 0.8) -> None:
    user32 = ctypes.windll.user32
    user32.SetCursorPos(x, y)
    time.sleep(0.2)
    user32.mouse_event(0x0002, 0, 0, 0, 0)
    user32.mouse_event(0x0004, 0, 0, 0, 0)
    time.sleep(wait)

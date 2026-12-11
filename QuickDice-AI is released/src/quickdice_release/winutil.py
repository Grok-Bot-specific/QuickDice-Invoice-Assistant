"""不发消息的窗口文字读取。

2026-11-30 18:35 实测：后台线程用 win32gui.GetWindowText 枚举所有窗口时，碰到本程序自己的窗口会
同步发 WM_GETTEXT 给界面线程并一直等回复；pywin32 调用期间不释放 GIL，界面线程这时若在等 GIL
（处理日志信号），两边互等 → 整个程序卡死（界面「无响应」、CPU 为 0、日志停住）。
InternalGetWindowText 直接读系统保存的窗口文字，不发任何消息，不会死锁。
"""
from __future__ import annotations

import ctypes

_user32 = ctypes.windll.user32
_user32.InternalGetWindowText.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
_user32.InternalGetWindowText.restype = ctypes.c_int


def window_text(hwnd) -> str:
    """读窗口/控件文字，不给目标窗口发消息。失败返回空串。"""
    try:
        buf = ctypes.create_unicode_buffer(512)
        n = _user32.InternalGetWindowText(int(hwnd), buf, 512)
        return buf.value[:n] if n > 0 else ""
    except Exception:
        return ""

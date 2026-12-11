"""列出某进程（或全部 python 进程）的可见顶层窗口 + 子窗口标题，用于判断是否弹了模态框。"""
from __future__ import annotations

import ctypes
import sys

user32 = ctypes.windll.user32
# 125% 缩放下不做 DPI awareness 会拿到逻辑坐标，和截图的物理像素差 1.25 倍，
# 点按钮会系统性偏左偏上（2026-11-20 实测踩到）。
ctypes.windll.shcore.SetProcessDpiAwareness(2)
WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)


def title_of(hwnd: int) -> str:
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def cls_of(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def walk(hwnd: int, pid: int, want: int, out: list[str], depth: int = 0) -> None:
    cur_pid = ctypes.c_ulong()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(cur_pid))
    if cur_pid.value == want and user32.IsWindowVisible(hwnd):
        text = title_of(hwnd)
        rc = ctypes.create_string_buffer(16)
        user32.GetWindowRect(hwnd, rc)
        left, top, right, bottom = ctypes.cast(rc, ctypes.POINTER(ctypes.c_long * 4)).contents
        out.append(f"{'  ' * depth}[{cls_of(hwnd)}] 0x{hwnd:X} ({left},{top})-({right},{bottom}) {text!r}")
    children: list[int] = []

    def cb(child, _):
        children.append(int(child))
        return True

    user32.EnumChildWindows(hwnd, WNDENUMPROC(cb), 0)
    for child in children:
        walk(child, pid, want, out, depth + 1)


def main() -> int:
    want = int(sys.argv[1]) if len(sys.argv) > 1 else 0
    tops: list[int] = []

    def cb(hwnd, _):
        tops.append(int(hwnd))
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    lines: list[str] = []
    for hwnd in tops:
        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if want and pid.value != want:
            continue
        if not user32.IsWindowVisible(hwnd):
            continue
        text = title_of(hwnd)
        if not text:
            continue
        lines.append(f"PID {pid.value} [{cls_of(hwnd)}] 0x{hwnd:X} {text!r}")
        sub: list[str] = []
        walk(hwnd, pid.value, pid.value, sub, 1)
        lines.extend(sub)
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

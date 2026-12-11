"""输入法保障：录入前强制切到英文键盘布局，避免拼音/中文输入法污染输入。

RPA 用 SendInput 全局注入按键，输入法跟随前台窗口。中文输入法处于激活态时，
`ctrl+v` 之前的字符可能被输入法拦截成候选词，导致字段写入错乱。
"""
from __future__ import annotations

import ctypes
import time

user32 = ctypes.windll.user32

WM_INPUTLANGCHANGEREQUEST = 0x0050
EN_US_LAYOUT = "00000409"

# 子进程切英文前把原布局记下来。用户点「停止」时子进程被 terminate，
# InputGuard.__exit__ 不执行，GUI 靠这个文件把输入法恢复回去。
from ..paths import DATA_DIR

LAYOUT_FILE = DATA_DIR / "im-layout.txt"


def _save_original(layout: int) -> None:
    try:
        from ..paths import atomic_write_text
        atomic_write_text(LAYOUT_FILE, f"{int(layout):x}")
    except Exception:
        pass


def restore_input_method() -> bool:
    """按录入前记录的布局恢复输入法（跨进程用）。

    没记录时退回简体中文（0x0804），至少不会把用户锁在英文键盘上。
    """
    layout = 0
    try:
        layout = int(LAYOUT_FILE.read_text(encoding="utf-8").strip() or "0", 16)
    except Exception:
        layout = 0
    if not layout:
        try:
            layout = user32.LoadKeyboardLayoutW("00000804", 1)
        except Exception:
            return False
    try:
        hwnd = user32.GetForegroundWindow()
        user32.ActivateKeyboardLayout(layout, 0)
        if hwnd:
            user32.PostMessageW(hwnd, WM_INPUTLANGCHANGEREQUEST, 0, layout)
        return True
    except Exception:
        return False


class InputGuard:
    """进入时切英文布局，退出时恢复原布局。"""

    def __init__(self) -> None:
        self._original = 0
        self._english = 0
        self._switched = False

    def __enter__(self) -> "InputGuard":
        self.switch()
        return self

    def __exit__(self, *_exc) -> None:
        self.restore()

    def switch(self) -> bool:
        try:
            self._original = user32.GetKeyboardLayout(0)
            if self._original:
                _save_original(self._original)
            self._english = user32.LoadKeyboardLayoutW(EN_US_LAYOUT, 1)
            if not self._english:
                return False
            hwnd = user32.GetForegroundWindow()
            # 先尝试线程级激活，再通知前台窗口，双保险
            user32.ActivateKeyboardLayout(self._english, 0)
            if hwnd:
                user32.PostMessageW(hwnd, WM_INPUTLANGCHANGEREQUEST, 0, self._english)
            time.sleep(0.3)
            self._switched = self._current_language() == self._english
            return self._switched
        except Exception:
            return False

    def restore(self) -> None:
        if not self._switched or not self._original:
            return
        try:
            hwnd = user32.GetForegroundWindow()
            user32.ActivateKeyboardLayout(self._original, 0)
            if hwnd:
                user32.PostMessageW(hwnd, WM_INPUTLANGCHANGEREQUEST, 0, self._original)
            time.sleep(0.2)
        except Exception:
            pass
        self._switched = False

    @staticmethod
    def _current_language() -> int:
        try:
            hwnd = user32.GetForegroundWindow()
            tid = user32.GetWindowThreadProcessId(hwnd, None)
            return user32.GetKeyboardLayout(tid)
        except Exception:
            return 0

    @staticmethod
    def caps_on() -> bool:
        return bool(user32.GetKeyState(0x14) & 1)


def ensure_english() -> bool:
    """一次性切换，供脚本直接调用。返回是否切换成功。"""
    guard = InputGuard()
    return guard.switch()

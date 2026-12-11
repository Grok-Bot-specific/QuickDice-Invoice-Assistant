"""给「QuickDice 录票助手」窗口发快捷键（AI 驱动用户已启动实例的唯一通道）。

用法：
    python scripts/hotkey.py ctrl+i
    python scripts/hotkey.py ctrl+return
    python scripts/hotkey.py esc

只找可见、标题含「录票助手」的顶层窗口，置前后发键，不 spawn 任何进程。
"""
from __future__ import annotations

import ctypes
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import keys  # noqa: E402

user32 = ctypes.windll.user32
WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

ALIAS = {"ctrl+enter": "ctrl+return", "ctrl+return": "ctrl+return"}
# keys.VK 里叫 enter（VK_RETURN），"return" 会 KeyError；而且 chord 在 down 阶段
# 抛错时已按下的 ctrl 不会被释放，会卡住键盘（2026-11-20 实测踩到）。
KEY_NAMES = {"return": "enter", "esc": "esc"}


def find_window() -> tuple[int, str] | None:
    hits: list[tuple[int, str]] = []

    def callback(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value
        if "录票助手" in title:
            hits.append((int(hwnd), title))
        return True

    user32.EnumWindows(WNDENUMPROC(callback), 0)
    return hits[0] if hits else None


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("usage: hotkey.py ctrl+i | ctrl+o | ctrl+return | ctrl+s | esc")
        return 2
    combo = ALIAS.get(argv[1].lower(), argv[1].lower())
    found = find_window()
    if found is None:
        print("未找到「QuickDice 录票助手」窗口（应用可能没启动）")
        return 3
    hwnd, title = found
    print(f"target: 0x{hwnd:X} {title}")
    if not keys.activate(hwnd):
        print("窗口置前失败")
        return 4
    time.sleep(0.4)
    parts = [KEY_NAMES.get(p, p) for p in combo.split("+")]
    try:
        keys.chord(*parts)
    except Exception:
        for name in parts[:-1]:
            try:
                keys.up(name)
            except Exception:
                pass
        raise
    print(f"sent: {combo}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

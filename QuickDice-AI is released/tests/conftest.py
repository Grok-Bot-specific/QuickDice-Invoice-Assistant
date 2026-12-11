"""测试保险：离屏运行，任何测试都不许碰真实桌面（用户可能正在用 ERP）、不许等真实时间、不许花钱调 AI。"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest


@pytest.fixture(autouse=True)
def no_real_desktop(monkeypatch):
    """枚举窗口一律返回空；点鼠标、按键盘、切前台、发窗口消息一律拦下并记账，有记录就判失败。"""
    import ctypes
    import time
    import urllib.request

    import win32gui
    from PIL import Image, ImageGrab

    touched: list[str] = []

    def _blocked(name):
        def _f(*_a, **_k):
            touched.append(name)
            return 0
        return _f

    for name in ("EnumWindows", "EnumChildWindows"):
        monkeypatch.setattr(win32gui, name, lambda *_a, **_k: None)
    for name in ("SendMessage", "PostMessage", "SetForegroundWindow", "ShowWindow"):
        monkeypatch.setattr(win32gui, name, _blocked(f"win32gui.{name}"))
    user32 = ctypes.windll.user32
    monkeypatch.setattr(user32, "EnumWindows", lambda *_a: 1)
    for name in ("keybd_event", "mouse_event", "SetCursorPos", "SetForegroundWindow", "ShowWindow", "PostMessageW"):
        monkeypatch.setattr(user32, name, _blocked(f"user32.{name}"))
    monkeypatch.setattr(ImageGrab, "grab", lambda *_a, **_k: Image.new("RGB", (400, 200), "white"))
    monkeypatch.setattr(urllib.request, "urlopen", _blocked("联网"))

    # 假时钟：sleep 不真等，但 time.time() 会往前走，超时逻辑照样能测
    clock = {"t": 1_800_000_000.0}

    def _sleep(seconds=0.0):
        clock["t"] += max(float(seconds), 0.01)

    def _time():
        clock["t"] += 0.001
        return clock["t"]

    monkeypatch.setattr(time, "sleep", _sleep)
    monkeypatch.setattr(time, "time", _time)
    yield touched
    assert not touched, f"测试碰到了真实桌面或网络：{sorted(set(touched))}"

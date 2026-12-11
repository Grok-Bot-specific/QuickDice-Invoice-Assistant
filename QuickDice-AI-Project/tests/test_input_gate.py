"""R-107 输入闸门：所有键鼠输入前过闸；暂停时等、终止时停；绝不停在按键按下的半截。"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import keys  # noqa: E402


@pytest.fixture
def fake(monkeypatch):
    """把真正发输入的原函数换成记录器（闸门包装层保留）。"""
    sent = []
    calls = []
    keys._HELD.clear()
    keys.set_gate(lambda: calls.append(len(sent)))
    for name in ("mouse_event", "keybd_event", "SetCursorPos"):
        wrapper = getattr(keys.user32, name)
        assert getattr(wrapper, "_input_gate", False), name
        before = {"mouse_event": lambda f, *a: keys._mouse_flags(int(f)),
                  "keybd_event": lambda vk, s, f, *a: keys._key_flags(int(vk), int(f)),
                  "SetCursorPos": lambda *a: keys.gate() if not keys._HELD else None}[name]

        def make(n, b):
            def w(*args):
                b(*args)
                sent.append((n, args))
            return w
        monkeypatch.setattr(keys.user32, name, make(name, before))
    monkeypatch.setattr(keys.time, "sleep", lambda s: None)
    yield sent, calls
    keys.set_gate(None)
    keys._HELD.clear()


def test_wrappers_installed():
    for name in ("mouse_event", "keybd_event", "SetCursorPos", "SendInput"):
        assert getattr(getattr(keys.user32, name), "_input_gate", False), name


def test_chord_only_gated_before_first_key(fake):
    sent, calls = fake
    keys.chord("ctrl", "v")
    # 只在按下 Ctrl 之前过一次闸；Ctrl 按着时按 V 不再过闸
    assert calls == [0]
    assert not keys._HELD


def test_click_gated_once_before_move(fake):
    sent, calls = fake
    keys.click(10, 20)
    assert calls[0] == 0                      # 移动鼠标前过闸
    assert not keys._HELD                     # 抬起后不再算按着


def test_stop_raises_before_input_and_nothing_sent(fake):
    sent, calls = fake

    def stop():
        raise keys.StopRequested("用户终止")
    keys.set_gate(stop)
    with pytest.raises(keys.StopRequested):
        keys.click(10, 20)
    assert sent == []


def test_gate_not_reentrant(fake):
    sent, calls = fake
    depth = []

    def g():
        depth.append(1)
        keys.gate()                           # 闸门函数里再过闸：不重入
    keys.set_gate(g)
    keys.gate()
    assert depth == [1]

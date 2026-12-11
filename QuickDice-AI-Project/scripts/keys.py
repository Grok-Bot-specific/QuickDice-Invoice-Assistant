"Real keyboard input helpers: keybd_event based chords, plus click and text read."
import ctypes
import time

ctypes.windll.shcore.SetProcessDpiAwareness(2)
user32 = ctypes.windll.user32
imm32 = ctypes.windll.imm32


# ---------------------------------------------------------------------------
# 输入闸门（R-107，用户 2026-12-06：三个应用点了暂停还在动鼠标键盘、终止要等好几分钟）
#
# 原来暂停 / 终止只在几个大步骤之间检查，中间几十处直接点击、敲键照样执行。这里把进程里
# 所有键鼠输入的最底层都包一层：user32 的 mouse_event / keybd_event / SetCursorPos / SendInput、
# win32api 的同名函数、pywinauto 的 SendInput。任何一次输入之前先过闸门：
#   - 闸门函数由各应用登记（set_gate）：暂停时在里面等，终止时抛异常；
#   - 只在「没有键、没有鼠标键按着」时才过闸——绝不停在 Ctrl 按下还没松开的半截；
#   - 闸门函数自己发输入（如清弹窗）时不重入。
# 三个应用（录票、检查、发布）都会 import 这个模块，所以一处改动全部生效。
# ---------------------------------------------------------------------------
class StopRequested(BaseException):
    """用户点了终止：闸门在下一次输入前抛出，调用方据此安全收尾（各应用规则不同）。

    故意继承 BaseException：三个应用里到处是 `except Exception` 吞异常接着跑，终止要是被吞掉，
    程序会继续核对、纠错甚至保存。只有显式写了 `except StopRequested` 的地方才处理它。"""


_GATE = {"fn": None, "inside": False}
_HELD: set = set()                         # 还按着的键（vk）和鼠标键（"L" / "R" / "M"）


def set_gate(fn) -> None:
    """登记闸门函数：无参，暂停时阻塞，终止时抛异常；传 None 取消。"""
    _GATE["fn"] = fn


def gate() -> None:
    """手动过一次闸门（用于不经过底层输入函数的动作）。"""
    fn = _GATE["fn"]
    if fn is None or _GATE["inside"] or _HELD:
        return
    _GATE["inside"] = True
    try:
        fn()
    finally:
        _GATE["inside"] = False


_MOUSE_DOWN = {0x0002: "L", 0x0008: "R", 0x0020: "M"}
_MOUSE_UP = {0x0004: "L", 0x0010: "R", 0x0040: "M"}


def _mouse_flags(flags) -> None:
    """mouse_event / SendInput 鼠标标志：按下前过闸、记住按着；抬起时放掉。"""
    downs = [b for f, b in _MOUSE_DOWN.items() if flags & f]
    ups = [b for f, b in _MOUSE_UP.items() if flags & f]
    if downs or not ups:
        gate()
    _HELD.update(downs)
    _HELD.difference_update(ups)


def _key_flags(vk, flags) -> None:
    if flags & 0x0002:                      # KEYEVENTF_KEYUP
        _HELD.discard(("k", vk))
    else:
        gate()
        _HELD.add(("k", vk))


def _wrap(owner, name, before) -> None:
    orig = getattr(owner, name, None)
    if orig is None or getattr(orig, "_input_gate", False):
        return

    def wrapper(*args, **kwargs):
        try:
            before(*args)
        except StopRequested:
            raise
        except Exception:
            pass                             # 闸门里的其他异常（读状态失败之类）不能挡住输入
        return orig(*args, **kwargs)

    setattr(wrapper, "_input_gate", True)
    try:
        setattr(owner, name, wrapper)
    except (AttributeError, TypeError):
        pass


def _sendinput_before(count, inputs, *_rest) -> None:
    try:
        n = int(count)
        for i in range(n):
            item = inputs[i]
            kind = int(getattr(item, "type", -1))
            if kind == 0:                    # INPUT_MOUSE
                _mouse_flags(int(item._.mi.dwFlags))
            elif kind == 1:                  # INPUT_KEYBOARD
                _key_flags(int(item._.ki.wVk) or int(item._.ki.wScan), int(item._.ki.dwFlags))
    except StopRequested:
        raise
    except Exception:
        gate()


def _install_input_gate() -> None:
    _wrap(user32, "mouse_event", lambda flags, *a: _mouse_flags(int(flags)))
    _wrap(user32, "keybd_event", lambda vk, scan, flags, *a: _key_flags(int(vk), int(flags)))
    _wrap(user32, "SetCursorPos", lambda *a: gate() if not _HELD else None)
    _wrap(user32, "SendInput", _sendinput_before)
    try:
        import win32api
        _wrap(win32api, "mouse_event", lambda flags, *a: _mouse_flags(int(flags)))
        _wrap(win32api, "keybd_event", lambda vk, scan, flags=0, *a: _key_flags(int(vk), int(flags)))
        _wrap(win32api, "SetCursorPos", lambda *a: gate() if not _HELD else None)
    except Exception:
        pass
    try:
        import pywinauto.win32functions as w32f
        _wrap(w32f, "SendInput", _sendinput_before)
    except Exception:
        pass


_install_input_gate()

VK = {"ctrl": 0x11, "a": 0x41, "v": 0x56, "c": 0x43, "x": 0x58,
      "back": 0x08, "tab": 0x09, "enter": 0x0D, "esc": 0x1B,
      "down": 0x28, "up": 0x26, "left": 0x25, "right": 0x27,
      "home": 0x24, "end": 0x23,
      "delete": 0x2E, "shift": 0x10, "f5": 0x74}


def _vk(name):
    """支持特殊键名，以及单个字母/数字（VkKeyScanW 动态取码）。"""
    if name in VK:
        return VK[name]
    if len(name) == 1:
        return user32.VkKeyScanW(ord(name)) & 0xFF
    raise KeyError(name)


def down(name):
    user32.keybd_event(_vk(name), 0, 0, 0)
    time.sleep(0.05)


def up(name):
    user32.keybd_event(_vk(name), 0, 2, 0)
    time.sleep(0.05)


def tap(name, pause=0.12):
    down(name)
    up(name)
    time.sleep(pause)


def chord(*names, pause=0.15):
    for n in names[:-1]:
        down(n)
    tap(names[-1], pause)
    for n in reversed(names[:-1]):
        up(n)
    time.sleep(pause)


def move(x, y, pause=0.15):
    """把鼠标移到指定位置但不点击，用于让自绘按钮进入 hover 激活态。"""
    user32.SetCursorPos(int(x), int(y))
    time.sleep(pause)


def click(x, y, wait=0.4):
    user32.SetCursorPos(int(x), int(y))
    time.sleep(0.25)
    user32.mouse_event(0x0002, 0, 0, 0, 0)
    time.sleep(0.06)
    user32.mouse_event(0x0004, 0, 0, 0, 0)
    time.sleep(wait)


def double_click(x, y, wait=0.4):
    """真正的双击：两次按下间隔约 70ms，远小于系统双击阈值（默认 500ms）。"""
    user32.SetCursorPos(int(x), int(y))
    time.sleep(0.15)
    for _ in range(2):
        user32.mouse_event(0x0002, 0, 0, 0, 0)
        time.sleep(0.02)
        user32.mouse_event(0x0004, 0, 0, 0, 0)
        time.sleep(0.05)
    time.sleep(wait)


def right_click(x, y, wait=0.4):
    """右键：DevExpress 网格的"清空明细"只在右键菜单里。"""
    user32.SetCursorPos(int(x), int(y))
    time.sleep(0.25)
    user32.mouse_event(0x0008, 0, 0, 0, 0)   # RIGHTDOWN
    time.sleep(0.06)
    user32.mouse_event(0x0010, 0, 0, 0, 0)   # RIGHTUP
    time.sleep(wait)


def activate(hwnd, maximize=False, tries=3):
    """把窗口真正切到前台，返回是否成功。

    Windows 前台锁会静默拒绝 SetForegroundWindow：调用方以为切过去了，
    实际点击落在原前台窗口上（批处理时表现为"点了 Add New 却没反应"）。
    这里用「临时置顶 + 撤销置顶 + AttachThreadInput」组合强夺，并校验结果。
    """
    if maximize:
        user32.ShowWindow(hwnd, 3)
        time.sleep(0.4)
    for _ in range(tries):
        if user32.GetForegroundWindow() == hwnd:
            time.sleep(0.15)
            return True
        # HWND_TOPMOST(-1) 再 HWND_NOTOPMOST(-2)，SWP_NOSIZE|SWP_NOMOVE
        user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0003)
        user32.SetWindowPos(hwnd, -2, 0, 0, 0, 0, 0x0003)
        fg = user32.GetForegroundWindow()
        tid_fg = user32.GetWindowThreadProcessId(fg, None)
        tid_t = user32.GetWindowThreadProcessId(hwnd, None)
        user32.AttachThreadInput(tid_fg, tid_t, True)
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        user32.AttachThreadInput(tid_fg, tid_t, False)
        time.sleep(0.5)
    return user32.GetForegroundWindow() == hwnd

"""手工录票观察器 v3：前台窗口 + 鼠标点击，记录界面切换与真实响应耗时。

v3 相对 v2 的改动：
  · 窗口「停留时长」：每次前台切换时补一条 focus_end，带该窗口停留秒数，
    不再需要靠相邻时间戳硬推（切到 Excel 复制邮件时也能算准）；
  · 弹窗「存在时长」：弹窗消失时补一条 dialog_end，带从出现到关闭的秒数；
  · 会话开头记录运行环境（主机名、系统、屏幕分辨率、DPI、是否打包运行），
    跨机器汇总数据时才能解释坐标热区差异；
  · 输出路径可配置：--out 指定文件，打包成 exe 时默认写 exe 同目录 data/，
    写不进去再回退到 %LOCALAPPDATA%\\QuickDiceWatcher\\data；
  · 无参数运行时行为与 v2 完全一致（仍写 <项目>/data/timeline-manual.jsonl），
    客户版 GUI「异常 → 录票采集器」按钮不受影响。

v2 相对 v1 的关键改动：
  · 增加鼠标左键按下采集（GetAsyncKeyState 轮询，不装钩子、不进钩子链）；
  · 有了点击时刻，就能精确算出「点完 → 新窗出现」的间隔；
  · 点击坐标可用于反推操作类型（Add New / Save / Paste 都是固定坐标）；
  · 控制台标题栏实时显示计数，不必切过来看。

设计约束（对应 CLAUDE.md §3.2「下拉展开后禁止枚举窗口」）：
  · 不调用 EnumWindows，不遍历控件树，不截图；
  · 鼠标只读按键状态，不拦截、不修改任何输入；
  · 唯一主动读取：ERP 标准弹窗（#32770）首次出现时读一次正文与按钮。

输出：默认 <项目>\\data\\timeline-manual.jsonl（追加写）
     打包运行时 <exe目录>\\data\\timeline-<时间戳>.jsonl

用法：
    .venv\\Scripts\\python.exe scripts\\watch_erp.py
    或双击 scripts\\watch-erp.cmd   （Ctrl+C 停止）
    打包版：双击 QuickDiceWatcher.exe（或包内「1-开始收集.cmd」）
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import platform
import re
import socket
import sys
import time
from ctypes import wintypes
from datetime import datetime
from pathlib import Path

DEFAULT_OUT = Path(__file__).resolve().parents[1] / "data" / "timeline-manual.jsonl"
OUT = DEFAULT_OUT      # 实际路径在 main() 里确定
POLL = 0.02          # 20ms 轮询鼠标；Windows 实际调度约 32ms
FOCUS_EVERY = 5      # 每 5 轮查一次前台窗口
ERP_HINT = "QuickDice ERP"
VK_LBUTTON = 0x01

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.CreateMutexW.restype = wintypes.HANDLE
WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

ERROR_ALREADY_EXISTS = 183
_MUTEX = None      # 全局持有，进程退出时由系统释放

_EXE_CACHE: dict[int, str] = {}


def _single_instance() -> bool:
    """已有实例在采集时返回 False。避免误双击两次写出两份重叠数据。"""
    global _MUTEX
    ctypes.set_last_error(0)          # 成功时系统不清 last error，先清零再判 183
    _MUTEX = kernel32.CreateMutexW(None, False, "Local\\QuickDiceWatcher.Singleton")
    return ctypes.get_last_error() != ERROR_ALREADY_EXISTS


def _text(hwnd: int) -> str:
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buffer = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buffer, length + 1)
    return buffer.value


def _class(hwnd: int) -> str:
    buffer = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buffer, 256)
    return buffer.value


def _pid(hwnd: int) -> int:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def _exe(pid: int) -> str:
    if pid in _EXE_CACHE:
        return _EXE_CACHE[pid]
    name = ""
    handle = kernel32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
    if handle:
        try:
            size = wintypes.DWORD(1024)
            buffer = ctypes.create_unicode_buffer(1024)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                name = buffer.value.rsplit("\\", 1)[-1]
        finally:
            kernel32.CloseHandle(handle)
    _EXE_CACHE[pid] = name
    return name


def _rect(hwnd: int) -> list[int]:
    box = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(box))
    return [box.left, box.top, box.right - box.left, box.bottom - box.top]


def _cursor() -> tuple[int, int]:
    point = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(point))
    return point.x, point.y


def _left_down() -> bool:
    return bool(user32.GetAsyncKeyState(VK_LBUTTON) & 0x8000)


def _alive(hwnd: int) -> bool:
    """弹窗是否仍然存在且可见。IsWindow 对已销毁句柄返回 0。"""
    try:
        return bool(user32.IsWindow(hwnd)) and bool(user32.IsWindowVisible(hwnd))
    except OSError:
        return False


def _describe(hwnd: int) -> dict:
    pid = _pid(hwnd)
    return {
        "hwnd": hwnd,
        "title": _text(hwnd)[:300],
        "class": _class(hwnd),
        "pid": pid,
        "exe": _exe(pid),
        "rect": _rect(hwnd),
    }


def _read_dialog(hwnd: int) -> dict:
    """读一次标准弹窗的正文与按钮。只在 #32770 首次出现时调用。"""
    texts: list[str] = []
    buttons: list[str] = []

    def callback(child, _param):
        try:
            cls = _class(child)
            label = _text(child)
            if not label:
                return True
            if cls == "Static":
                texts.append(label[:400])
            elif cls == "Button":
                buttons.append(label[:60])
        except Exception:
            pass
        return True

    try:
        user32.EnumChildWindows(hwnd, WNDENUMPROC(callback), 0)
    except Exception:
        pass
    return {"title": _text(hwnd)[:300], "texts": texts, "buttons": buttons}


def _version(title: str) -> str:
    match = re.search(r"V-?\d+\.\d+\.\d+\.\d+", title or "")
    return match.group(0) if match else ""


def _setup_stdout() -> None:
    """控制台代码页多为 936，ERP 标题里的阿拉伯语字符会让 print 抛 UnicodeEncodeError
    直接把采集器打崩（v3 实机踩过）。改成不可编码字符替换输出，采集不中断。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass


def _env() -> dict:
    """运行环境快照：跨机器汇总时用来解释坐标与耗时差异。"""
    try:
        dpi = int(user32.GetDpiForSystem())       # Win10 1607+，旧系统会抛 AttributeError
    except (AttributeError, OSError):
        dpi = 0
    return {
        "host": socket.gethostname(),
        "user": os.environ.get("USERNAME", ""),
        "os": platform.platform(),
        "screen": [user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)],
        "dpi": dpi,
        "packaged": bool(getattr(sys, "frozen", False)),
        "script": Path(sys.executable if getattr(sys, "frozen", False) else __file__).name,
    }


def _pick_out(explicit: str | None, tag: str) -> Path:
    """决定输出文件。显式 --out 优先；打包运行时写自身 data/，失败回退 LOCALAPPDATA。"""
    if explicit:
        return Path(explicit)
    if not getattr(sys, "frozen", False):
        return DEFAULT_OUT
    base = Path(sys.executable).resolve().parent
    local = os.environ.get("LOCALAPPDATA", "")
    folders = [base / "data"]
    if local:
        folders.append(Path(local) / "QuickDiceWatcher" / "data")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    name = f"timeline-{tag}-{stamp}.jsonl" if tag else f"timeline-{stamp}.jsonl"
    for folder in folders:
        try:
            folder.mkdir(parents=True, exist_ok=True)
            probe = folder / ".write-probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except OSError:
            continue
        return folder / name
    raise SystemExit(f"没有可写的数据目录（已试）：\n  " + "\n  ".join(str(f) for f in folders))


def main(argv: list[str] | None = None) -> int:
    global OUT
    parser = argparse.ArgumentParser(description="ERP 手工录票观察器（窗口/点击/弹窗时长）")
    parser.add_argument("--out", help="输出 jsonl 路径（默认见文件头注释）")
    parser.add_argument("--tag", default="", help="文件名前缀，便于区分采集人")
    args = parser.parse_args(argv)
    _setup_stdout()
    if not _single_instance():
        print("已经有一个采集器在运行了。窗口标题里能看到点击计数，切回去继续用即可。")
        return 2
    OUT = _pick_out(args.out, args.tag)
    OUT.parent.mkdir(parents=True, exist_ok=True)

    handle = OUT.open("a", encoding="utf-8", buffering=1)
    started = datetime.now()

    def emit(record: dict) -> None:
        record.setdefault("at", datetime.now().isoformat(timespec="milliseconds"))
        try:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError:
            pass

    env = _env()
    emit({"kind": "session_start", "note": "手工录票观察器 v3（含停留时长与弹窗时长）",
          "env": env, "tag": args.tag})
    print(f"记录中 → {OUT}", flush=True)
    print(f"机器：{env['host']} / 屏幕 {env['screen'][0]}x{env['screen'][1]} / DPI {env['dpi']}", flush=True)
    print("切到 ERP 正常操作即可。窗口可最小化，不要关闭。Ctrl+C 结束。\n", flush=True)

    last_hwnd = 0
    last_info: dict | None = None
    last_focus_at = started
    down = False
    seen_dialogs: set[int] = set()
    open_dialogs: dict[int, dict] = {}     # hwnd -> {at, title}
    version = ""
    clicks = 0
    rounds = 0

    def close_focus(now: datetime) -> None:
        """给上一段前台窗口收尾，写出精确停留时长。"""
        if not last_hwnd or last_info is None:
            return
        emit({"kind": "focus_end", "hwnd": last_hwnd,
              "title": last_info.get("title", ""), "class": last_info.get("class", ""),
              "exe": last_info.get("exe", ""),
              "seconds": round((now - last_focus_at).total_seconds(), 2)})

    try:
        while True:
            rounds += 1

            # --- 鼠标左键按下沿 ---
            pressed = _left_down()
            if pressed and not down:
                x, y = _cursor()
                hwnd = user32.GetForegroundWindow()
                info = _describe(hwnd)
                info.pop("rect", None)
                emit({"kind": "click", "x": x, "y": y, **info})
                clicks += 1
                if clicks % 10 == 0:
                    kernel32.SetConsoleTitleW(
                        f"ERP观察中 · 点击 {clicks} · 弹窗 {len(seen_dialogs)}")
            down = pressed

            # --- 前台窗口变化 ---
            if rounds % FOCUS_EVERY == 0:
                now = datetime.now()
                hwnd = user32.GetForegroundWindow()
                if hwnd and hwnd != last_hwnd:
                    close_focus(now)
                    info = _describe(hwnd)
                    emit({"kind": "focus", **info})
                    last_hwnd, last_info, last_focus_at = hwnd, info, now

                    is_erp = ERP_HINT in info["title"]
                    if is_erp and not version:
                        version = _version(info["title"])

                    extra = ""
                    if info["class"] == "#32770" and hwnd not in seen_dialogs:
                        seen_dialogs.add(hwnd)
                        body = _read_dialog(hwnd)
                        emit({"kind": "dialog", "pid": info["pid"], "exe": info["exe"], **body})
                        # miss=-1：本轮刚记下，跳过一轮不判定；之后连续两轮不可见才算真的关掉
                        open_dialogs[hwnd] = {"at": now, "title": body["title"], "miss": -1}
                        first = (body["texts"][:1] or [body["title"]])[0]
                        extra = f"  [弹窗] {first[:40]}"

                    label = "ERP" if is_erp else "其他"
                    print(f"{datetime.now():%H:%M:%S} {label:4s} "
                          f"{info['title'][:46]}{extra}", flush=True)

                # --- 弹窗消失 → 记存在时长 ---
                for dhwnd, meta in list(open_dialogs.items()):
                    if meta["miss"] < 0:
                        meta["miss"] = 0                  # 本轮刚记下的，先放过一轮
                        continue
                    if _alive(dhwnd):
                        meta["miss"] = 0
                        continue
                    meta["miss"] += 1
                    if meta["miss"] < 2:
                        continue
                    emit({"kind": "dialog_end", "hwnd": dhwnd, "title": meta["title"],
                          "seconds": round((now - meta["at"]).total_seconds(), 2)})
                    del open_dialogs[dhwnd]

            time.sleep(POLL)
    except KeyboardInterrupt:
        end = datetime.now()
        close_focus(end)
        for dhwnd, meta in open_dialogs.items():
            emit({"kind": "dialog_end", "hwnd": dhwnd, "title": meta["title"],
                  "seconds": round((end - meta["at"]).total_seconds(), 2), "cut": True})
        open_dialogs.clear()
        elapsed = (end - started).total_seconds()
        emit({"kind": "session_end", "seconds": round(elapsed, 1),
              "version": version, "dialogs": len(seen_dialogs), "clicks": clicks})
        print(f"\n已停止。{elapsed/60:.1f} 分钟，点击 {clicks} 次，弹窗 {len(seen_dialogs)} 个。")
        print(f"文件：{OUT}")
    finally:
        handle.close()
        kernel32.SetConsoleTitleW("ERP 手工录票观察器")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

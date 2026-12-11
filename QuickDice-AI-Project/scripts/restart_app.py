"""重启 QuickDice 录票助手：关旧实例 → 清残留锁 → 独立进程启动新的 → 等窗口出现。

为什么需要这个脚本：
1. GUI 必须脱离当前 shell 才能常驻。直接 `python launch_gui.pyw` 会随父进程退出，
   必须用 DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP。
2. 之前几次"启动后窗口消失"，根因不是启动方式，而是**旧实例没退干净**：
   `data/quickdice.sqlite3.lock` 还占着，新实例起来发现"已有实例运行"就自己退了。
   所以顺序必须是 关→等→清锁→起，不能省。

用法：
    python scripts/restart_app.py            # 重启
    python scripts/restart_app.py --no-close # 只启动（没有在跑的实例时）
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXE = ROOT / ".venv" / "Scripts" / "pythonw.exe"
GUI = ROOT / "scripts" / "launch_gui.pyw"
DATA = ROOT / "data"

CREATE_DETACHED = 0x00000008
CREATE_NEW_GROUP = 0x00000200


def find_gui_windows() -> list[int]:
    import win32gui

    hits: list[int] = []

    def cb(h, _):
        try:
            if "录票助手" in (win32gui.GetWindowText(h) or ""):
                hits.append(h)
        except Exception:
            pass
        return True

    win32gui.EnumWindows(cb, None)
    return hits


def find_gui_processes() -> list:
    import psutil

    out = []
    for p in psutil.process_iter(["pid", "cmdline"]):
        try:
            cl = " ".join(p.info["cmdline"] or [])
            if "launch_gui" in cl and ".venv" in cl:
                out.append(p)
        except Exception:
            pass
    return out


def close_running(timeout: float = 8.0) -> int:
    """先发 WM_CLOSE 让 Qt 正常收尾，超时再强杀。返回关掉的数量。"""
    import win32con
    import win32gui

    windows = find_gui_windows()
    for h in windows:
        try:
            win32gui.PostMessage(h, win32con.WM_CLOSE, 0, 0)
        except Exception:
            pass
    if not windows:
        return 0
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not (find_gui_windows() or find_gui_processes()):
            break
        time.sleep(0.4)
    for p in find_gui_processes():
        try:
            p.kill()
        except Exception:
            pass
    time.sleep(1.0)
    return len(windows)


def clear_lock() -> None:
    """删掉残留的实例锁。E 盘不能覆盖写，先 unlink 再新建是唯一可靠做法。"""
    lock = DATA / "quickdice.sqlite3.lock"
    if lock.exists():
        try:
            lock.unlink()
            print(f"  已清理残留锁 {lock.name}")
        except OSError as exc:
            print(f"  [warn] 清锁失败：{exc}")


def launch() -> int:
    """通过 launch.cmd 启动（2026-12-01 搬家后 launch-app.cmd 已删除，launch.cmd 默认数据目录相同）。

    不能用 subprocess.Popen + DETACHED_PROCESS：那只是脱离控制台，进程仍在本
    进程的 Job Object 里，宿主一收工就被连带杀掉（实测窗口出现后几分钟消失，
    启动日志只有 START 没有 EXIT）。走 os.startfile 交给 explorer 拉起 cmd，
    进程归 shell 管辖，才真正独立于当前会话。
    """
    cmd = ROOT / "launch.cmd"
    if cmd.exists():
        os.startfile(str(cmd))
        return 0
    if not EXE.exists():
        raise SystemExit(f"找不到 {EXE}")
    subprocess.Popen(
        [str(EXE), str(GUI), "--data-dir", str(DATA).replace("\\", "/")],
        cwd=str(ROOT),
        creationflags=CREATE_DETACHED | CREATE_NEW_GROUP,
        close_fds=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return 0


def wait_ready(timeout: float = 40.0) -> list[int]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        wins = find_gui_windows()
        if wins:
            return wins
        time.sleep(1.0)
    return []


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="重启 QuickDice 录票助手")
    ap.add_argument("--no-close", action="store_true", help="不关已有实例，只启动")
    ap.add_argument("--timeout", type=float, default=40.0, help="等窗口出现的秒数")
    args = ap.parse_args(argv)

    if not args.no_close:
        n = close_running()
        print(f"关闭旧实例：{n} 个窗口" if n else "没有在运行的实例")
        clear_lock()

    pid = launch()
    print(f"已启动 pid={pid}，等待窗口…")
    wins = wait_ready(args.timeout)
    if not wins:
        print("窗口未出现。用 launch-debug.cmd 看具体报错。")
        return 1
    import win32con
    import win32gui

    for h in wins:
        try:
            if win32gui.IsIconic(h):
                win32gui.ShowWindow(h, win32con.SW_RESTORE)
            win32gui.ShowWindow(h, win32con.SW_MAXIMIZE)
        except Exception:
            pass
    print(f"就绪：{len(wins)} 个窗口 {wins}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

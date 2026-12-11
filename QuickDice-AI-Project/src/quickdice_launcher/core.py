"""启动器的非界面部分：找项目、查是否已在运行、拉起子进程、判定启动失败。

不依赖 Qt，便于离屏测试。所有路径都从「套件根目录」（exe 所在文件夹）推出，不写死盘符。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

BASE_PROJECT = "QuickDice-AI-Project"
STARTUP_WATCH_SECONDS = 5.0
WINDOW_WAIT_SECONDS = 120.0  # 最多等这么久让程序窗口出来，期间选择窗显示「正在打开」


@dataclass(frozen=True)
class AppSpec:
    key: str  # "entry" / "inspect" / "release"
    title: str  # 按钮文字
    name: str  # 提示里用的简称
    hint: str  # 按钮下方的一句说明
    folder: str  # 项目文件夹名（与 exe 同级）
    module: str | None  # python -m 的模块；None 表示用 script
    script: str | None  # 相对项目文件夹的启动脚本
    cmdline_marks: tuple[str, ...]  # 在进程命令行里识别它的特征

    def project_dir(self, root: Path) -> Path:
        return root / self.folder


APPS: tuple[AppSpec, ...] = (
    AppSpec("entry", "我要录票", "录票", "识别发票 PDF，自动录入 ERP 采购发票",
            BASE_PROJECT, None, "scripts/launch_gui.pyw", ("launch_gui.pyw", "-m quickdice.ui")),
    AppSpec("inspect", "我要检票", "检票", "逐张核对已录入的发票，自动纠错",
            "QuickDice-AI-inspect", "quickdice_inspect", None, ("quickdice_inspect",)),
    AppSpec("release", "我要发布", "发布", "发布前 9 项核对，通过后自动过账",
            "QuickDice-AI is released", "quickdice_release", None, ("quickdice_release",)),
)


def suite_root_default() -> Path:
    """未指定 --root 时：本文件在 录票/src/quickdice_launcher/ 下，上三级就是套件根。"""
    return Path(__file__).resolve().parents[3]


def local_runtime() -> Path:
    """本机硬盘上的运行环境（可选）。项目放在 USB 盘 / 机械盘时，从这里启动快得多。"""
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "QuickDice ERP Solutions" / "runtime"


def venv_python(root: Path, windowed: bool = True) -> Path:
    """三个程序用的 Python：环境变量 QUICKDICE_PYTHON > 套件自带 runtime\\python > 本机运行环境 > 录票项目的 .venv。

    2026-12-02 实测：E 盘（USB 机械盘）故障时，从 E 盘 .venv 启动检票 17 分钟都建不出主窗口，
    同一份代码换 C 盘运行环境 20 秒建好。本机运行环境不存在时自动用 .venv，不写死盘符。
    """
    exe = "pythonw.exe" if windowed else "python.exe"
    override = os.environ.get("QUICKDICE_PYTHON", "").strip()
    if override:
        p = Path(override)
        alt = p.with_name(exe)
        return alt if alt.exists() else p
    # 随套件下载的运行环境（<套件根>\runtime\python）：下载即用，不需要装 Python
    from .runtime_setup import runtime_python

    bundled = runtime_python(root, windowed=windowed)
    if bundled.exists():
        return bundled
    local = local_runtime() / "Scripts" / exe
    if local.exists():
        return local
    return root / BASE_PROJECT / ".venv" / "Scripts" / exe


def log_dir(root: Path) -> Path:
    return root / BASE_PROJECT / "data" / "launcher-logs"


def running_record(root: Path) -> Path:
    return root / BASE_PROJECT / "data" / "launcher-running.json"


def missing_parts(root: Path, app: AppSpec) -> list[str]:
    """启动前检查：缺什么就用中文列出来。"""
    problems: list[str] = []
    if not venv_python(root).exists():
        problems.append("还没有运行环境。请在启动器里点「下载运行环境」，或双击录票文件夹里的 setup.cmd。")
    proj = app.project_dir(root)
    if not proj.is_dir():
        problems.append(f"找不到项目文件夹：{proj}")
    elif app.script and not (proj / app.script).exists():
        problems.append(f"找不到启动脚本：{proj / app.script}")
    elif app.module and not (proj / "src" / app.module).is_dir():
        problems.append(f"找不到程序代码：{proj / 'src' / app.module}")
    return problems


def clean_env() -> dict[str, str]:
    """子进程的环境变量。从打包的 exe 里启动时，去掉 exe 自己的临时目录，否则子进程会加载错 DLL / Tcl。"""
    env = dict(os.environ)
    bundle = getattr(sys, "_MEIPASS", "")
    if not bundle:
        return env
    for key in list(env):
        if key.upper().startswith("_PYI") or key.upper() in ("TCL_LIBRARY", "TK_LIBRARY", "_MEIPASS2", "PYTHONHOME"):
            del env[key]
    env["PATH"] = os.pathsep.join(p for p in env.get("PATH", "").split(os.pathsep) if not p.startswith(bundle))
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.kernel32.SetDllDirectoryW(None)
    return env


def build_command(root: Path, app: AppSpec) -> tuple[list[str], dict[str, str], Path]:
    proj = app.project_dir(root)
    py = str(venv_python(root))
    if app.script:
        cmd = [py, str(proj / app.script)]
    else:
        cmd = [py, "-m", str(app.module)]
    env = clean_env()
    env["PYTHONUTF8"] = "1"
    if app.module:
        old = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = str(proj / "src") + (os.pathsep + old if old else "")
    return cmd, env, proj


def find_running(apps: tuple[AppSpec, ...] = APPS) -> tuple[AppSpec, int] | None:
    """扫描本机进程命令行，找已在运行的三个程序之一（含用原 launch.cmd 打开的）。"""
    try:
        import psutil
    except ImportError:  # 没有 psutil 时退回只看记录文件
        return None
    me = os.getpid()
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            if proc.info["pid"] == me:
                continue
            name = (proc.info.get("name") or "").lower()
            if not name.startswith("python"):
                continue
            line = " ".join(proc.info.get("cmdline") or [])
        except (psutil.Error, OSError):
            continue
        for app in apps:
            if any(mark in line for mark in app.cmdline_marks):
                return app, int(proc.info["pid"])
    return None


def write_record(root: Path, app: AppSpec, pid: int, log: Path) -> None:
    rec = running_record(root)
    data = {"app": app.key, "pid": pid, "log": str(log), "started": datetime.now().isoformat(timespec="seconds")}
    tmp = rec.with_suffix(".tmp")
    try:
        rec.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, rec)  # E 盘 exFAT：先写临时文件再替换
    except OSError:
        pass  # 记录只是参考，写不进去不影响启动


@dataclass
class LaunchResult:
    ok: bool
    pid: int = 0
    log: Path | None = None
    exit_code: int | None = None
    message: str = ""


def tail(path: Path, lines: int = 12) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return "\n".join(text.strip().splitlines()[-lines:])


def launch(root: Path, app: AppSpec, watch_seconds: float = STARTUP_WATCH_SECONDS,
           window_seconds: float = 0.0) -> LaunchResult:
    """拉起程序。window_seconds > 0 时一直等到它的窗口出现（或超时），期间退出都算启动失败。"""
    problems = missing_parts(root, app)
    if problems:
        return LaunchResult(False, message="\n".join(problems))
    cmd, env, cwd = build_command(root, app)
    logs = log_dir(root)
    logs.mkdir(parents=True, exist_ok=True)
    log = logs / f"{app.key}-{datetime.now():%Y%m%d-%H%M%S}.log"
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "DETACHED_PROCESS", 0)
    with open(log, "w", encoding="utf-8") as fh:
        proc = subprocess.Popen(cmd, cwd=str(cwd), env=env, stdout=fh, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, creationflags=flags, close_fds=True)
    write_record(root, app, proc.pid, log)
    started = time.monotonic()
    while time.monotonic() < started + max(watch_seconds, window_seconds):
        code = proc.poll()
        if code is not None:
            detail = tail(log)
            msg = f"{app.name}程序启动后 {time.monotonic() - started:.0f} 秒就退出了（退出码 {code}）。\n\n日志位置：\n{log}"
            if detail:
                msg += f"\n\n日志最后几行：\n{detail}"
            return LaunchResult(False, proc.pid, log, code, msg)
        if window_seconds and visible_windows(related_pids(proc.pid)):
            break
        time.sleep(0.3)
    return LaunchResult(True, proc.pid, log)


def desktop_dir() -> Path:
    """桌面文件夹（桌面被 OneDrive 接管时也对）。"""
    from win32com.shell import shell, shellcon

    return Path(shell.SHGetFolderPath(0, shellcon.CSIDL_DESKTOPDIRECTORY, None, 0))


def _points_to(link: Path, names: set[str]) -> bool:
    """快捷方式文件里写着这些程序名之一，就是指向我们的。

    直接读文件：打包成 exe 后用 Windows 接口读不出中文路径（2026-12-03 实测多建了一个）。
    """
    try:
        data = link.read_bytes()
    except OSError:
        return False
    return any(n.encode("utf-16-le") in data for n in names)


def ensure_desktop_shortcut(exe: Path) -> bool:
    """第一次启动时在桌面放快捷方式，新放了返回 True。

    - 认快捷方式看它指向哪里，不看名字：用户改名后照样能用，也不会再冒出一个。
    - 用户自己删掉后不再重建；程序换了位置，就更新原来那个（保留用户改的名字）。
    - 绝不覆盖桌面上别的程序的同名图标（2026-12-03 曾覆盖掉 ERP 的图标）。
    """
    mark = local_runtime().parent / "desktop-shortcut.txt"
    try:
        old = mark.read_text(encoding="utf-8").strip() if mark.exists() else ""
        if old == str(exe):
            return False
        import pythoncom
        from win32com.shell import shell

        pythoncom.CoInitialize()
        desk = desktop_dir()
        # 指向本程序的就是自己的，不管在哪个盘（换盘、重装后不会多出一个）
        names = {exe.name, Path(old).name} - {""}
        links = [p for p in desk.glob("*.lnk") if _points_to(p, names)]
        created = not links
        if created:
            names = [exe.stem, *(f"{exe.stem} {i}" for i in range(2, 10))]
            taken = {p.stem.casefold() for p in desk.iterdir()}
            links = [desk / f"{next(n for n in names if n.casefold() not in taken)}.lnk"]
        for path in links:
            link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink)
            link.SetPath(str(exe))
            link.SetWorkingDirectory(str(exe.parent))
            link.SetIconLocation(str(exe), 0)
            link.SetDescription("录票、检票、发布")
            link.QueryInterface(pythoncom.IID_IPersistFile).Save(str(path), 0)
        mark.parent.mkdir(parents=True, exist_ok=True)
        mark.write_text(str(exe), encoding="utf-8")
        return created
    except Exception:  # noqa: BLE001 - 放不了快捷方式不影响使用，下次启动再试
        return False


def related_pids(pid: int) -> set[int]:
    """pid 本身 + 它的所有子孙进程 + 是 python 的父进程。

    2026-12-02 实测：.venv 里的 pythonw.exe 只是启动壳，真正开窗口的是它拉起的子进程
    （基础解释器 pythonw.exe）。只看启动壳的 pid 会找不到窗口，「切换到它」失败。
    """
    pids = {pid}
    try:
        import psutil

        proc = psutil.Process(pid)
        pids.update(c.pid for c in proc.children(recursive=True))
        parent = proc.parent()
        if parent is not None and (parent.name() or "").lower().startswith("python"):
            pids.add(parent.pid)
    except Exception:
        pass
    return pids


def visible_windows(pids: set[int]) -> list[int]:
    """这些进程的可见、有标题的顶层窗口句柄。"""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    found: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _enum(hwnd, _lparam):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value in pids and user32.IsWindowVisible(hwnd) and user32.GetWindowTextLengthW(hwnd) > 0:
            found.append(hwnd)
        return True

    user32.EnumWindows(_enum, 0)
    return found


def bring_to_front(pid: int) -> bool:
    """把指定进程（含它的子进程）的主窗口切到前台。成功返回 True。"""
    found = visible_windows(related_pids(pid))
    if not found:
        return False
    import ctypes

    user32 = ctypes.windll.user32
    hwnd = found[0]
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    user32.BringWindowToTop(hwnd)
    if user32.SetForegroundWindow(hwnd):
        return True
    # Windows 不许后台进程抢前台（2026-12-02 实测返回 False）：先模拟按一下 Alt 解除前台锁再试
    user32.keybd_event(0x12, 0, 0, 0)
    user32.keybd_event(0x12, 0, 2, 0)
    if user32.SetForegroundWindow(hwnd):
        return True
    return user32.GetForegroundWindow() == hwnd

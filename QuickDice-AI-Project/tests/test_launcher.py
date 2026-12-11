"""启动器（quickdice_launcher）的离屏测试：不拉起真实的三个程序，不碰 ERP。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from quickdice_launcher import core


@pytest.fixture(autouse=True)
def _no_local_runtime(monkeypatch, tmp_path):
    """测试不受这台电脑上有没有装本机运行环境影响。"""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "空的"))
    monkeypatch.delenv("QUICKDICE_PYTHON", raising=False)


def _fake_suite(tmp_path: Path) -> Path:
    """搭一个最小的套件目录：录票 .venv 用当前解释器的拷贝路径代替（只需存在）。"""
    base = tmp_path / core.BASE_PROJECT
    (base / ".venv" / "Scripts").mkdir(parents=True)
    (base / ".venv" / "Scripts" / "pythonw.exe").write_bytes(b"")
    (base / "scripts").mkdir()
    (base / "scripts" / "launch_gui.pyw").write_text("", encoding="utf-8")
    for folder, module in (("QuickDice-AI-inspect", "quickdice_inspect"),
                           ("QuickDice-AI is released", "quickdice_release")):
        (tmp_path / folder / "src" / module).mkdir(parents=True)
    return tmp_path


def test_three_buttons_in_order():
    assert [a.title for a in core.APPS] == ["我要录票", "我要检票", "我要发布"]


def test_suite_root_default_is_parent_of_base_project():
    root = core.suite_root_default()
    assert (root / core.BASE_PROJECT / "src" / "quickdice_launcher").is_dir()


def test_missing_parts_ok_and_missing(tmp_path):
    root = _fake_suite(tmp_path)
    for app in core.APPS:
        assert core.missing_parts(root, app) == []
    empty = tmp_path / "empty"
    empty.mkdir()
    problems = core.missing_parts(empty, core.APPS[1])
    assert any("运行环境" in p for p in problems)
    assert any("项目文件夹" in p for p in problems)


def test_build_command_sets_pythonpath_for_module_apps(tmp_path):
    root = _fake_suite(tmp_path)
    cmd, env, cwd = core.build_command(root, core.APPS[2])
    assert cmd[1:] == ["-m", "quickdice_release"]
    assert env["PYTHONPATH"].split(os.pathsep)[0] == str(root / "QuickDice-AI is released" / "src")
    assert env["PYTHONUTF8"] == "1"
    cmd, _env, cwd = core.build_command(root, core.APPS[0])
    assert cmd[1].endswith("launch_gui.pyw") and cwd == root / core.BASE_PROJECT


def test_launch_reports_quick_exit_in_chinese(tmp_path, monkeypatch):
    root = _fake_suite(tmp_path)
    app = core.APPS[1]
    # 用真解释器跑一段立即报错退出的代码，模拟「子进程 5 秒内退出」
    monkeypatch.setattr(core, "build_command",
                        lambda r, a: ([sys.executable, "-c", "import sys; print('boom'); sys.exit(3)"],
                                      dict(os.environ), tmp_path))
    result = core.launch(root, app, watch_seconds=5)
    assert not result.ok and result.exit_code == 3
    assert "检票程序启动后" in result.message and "日志位置" in result.message
    assert result.log is not None and result.log.parent == core.log_dir(root)
    assert "boom" in result.message


def test_launch_success_writes_record(tmp_path, monkeypatch):
    root = _fake_suite(tmp_path)
    monkeypatch.setattr(core, "build_command",
                        lambda r, a: ([sys.executable, "-c", "import time; time.sleep(3)"],
                                      dict(os.environ), tmp_path))
    result = core.launch(root, core.APPS[0], watch_seconds=0.5)
    assert result.ok and result.pid > 0
    assert core.running_record(root).exists()


def test_launch_missing_env_does_not_start(tmp_path):
    result = core.launch(tmp_path, core.APPS[0])
    assert not result.ok and "找不到" in result.message


@pytest.mark.skipif(sys.platform != "win32", reason="只在 Windows 上检查进程扫描")
def test_find_running_ignores_unrelated_processes():
    fake = core.AppSpec("x", "t", "n", "h", "f", "m", None, ("__no_such_mark_zzz__",))
    assert core.find_running((fake,)) is None


def test_local_runtime_preferred_then_project_venv(tmp_path, monkeypatch):
    root = _fake_suite(tmp_path)
    assert core.venv_python(root) == root / core.BASE_PROJECT / ".venv" / "Scripts" / "pythonw.exe"
    local = core.local_runtime() / "Scripts" / "pythonw.exe"
    local.parent.mkdir(parents=True)
    local.write_bytes(b"")
    assert core.venv_python(root) == local
    # 套件自带的 runtime\python 比本机运行环境和 .venv 都优先
    bundled = root / "runtime" / "python"
    bundled.mkdir(parents=True)
    (bundled / "pythonw.exe").write_bytes(b"")
    (bundled / "python.exe").write_bytes(b"")
    assert core.venv_python(root) == bundled / "pythonw.exe"
    assert core.venv_python(root, windowed=False) == bundled / "python.exe"
    monkeypatch.setenv("QUICKDICE_PYTHON", str(tmp_path / "x" / "python.exe"))
    assert core.venv_python(root) == tmp_path / "x" / "python.exe"


def test_child_env_drops_bundle_leftovers(monkeypatch):
    """exe 里启动子进程：不能把 exe 的临时目录、Tcl 路径带过去，否则子进程会加载错文件。"""
    monkeypatch.setattr(sys, "_MEIPASS", r"C:\tmp\_MEI1", raising=False)
    monkeypatch.setenv("TCL_LIBRARY", "x")
    monkeypatch.setenv("_PYI_ARCHIVE_FILE", "x")
    monkeypatch.setenv("PATH", os.pathsep.join([r"C:\tmp\_MEI1", r"C:\Windows"]))
    env = core.clean_env()
    assert "TCL_LIBRARY" not in env and "_PYI_ARCHIVE_FILE" not in env and env["PATH"] == r"C:\Windows"


def test_launch_waits_for_window_and_reports_late_exit(tmp_path, monkeypatch):
    root = _fake_suite(tmp_path)
    monkeypatch.setattr(core, "build_command", lambda r, a: (
        [sys.executable, "-c", "import time, sys; time.sleep(1.5); sys.exit(4)"], dict(os.environ), tmp_path))
    late = core.launch(root, core.APPS[0], watch_seconds=0.2, window_seconds=20)
    assert not late.ok and late.exit_code == 4
    monkeypatch.setattr(core, "visible_windows", lambda _pids: [1])
    assert core.launch(root, core.APPS[0], watch_seconds=5, window_seconds=20).ok


def test_window_smoke(monkeypatch):
    """建窗口但不显示。"""
    from quickdice_launcher.window import ChooserWindow

    win = ChooserWindow(core.suite_root_default())
    assert [b.title_text for b in win.buttons.values()] == ["1. 我要录票", "2. 我要检票", "3. 我要发布"]
    monkeypatch.setattr(core, "find_running", lambda: None)
    monkeypatch.setattr(core, "launch", lambda *_a, **_k: core.LaunchResult(False, message="打不开的原因"))
    shown = []
    monkeypatch.setattr(win, "_dialog", lambda title, text, buttons: (shown.append((title, text)), win.tk.quit())[0] or "")
    win.buttons["inspect"].invoke()
    win.tk.after(5000, win.tk.quit)
    win.tk.mainloop()
    assert shown == [("检票程序没有打开", "打不开的原因")] and all(b.enabled for b in win.buttons.values())
    win.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 快捷方式")
def test_desktop_shortcut_created_once(tmp_path, monkeypatch):
    """首次启动放快捷方式；改名照用、不重复；删了不重建；挪位置更新原来那个；不覆盖别的程序。"""
    desk = tmp_path / "桌面"
    desk.mkdir()
    monkeypatch.setattr(core, "desktop_dir", lambda: desk)
    exe = tmp_path / "甲" / "QuickDice ERP 自动化助手.exe"
    moved = tmp_path / "乙" / exe.name
    for e in (exe, moved):
        e.parent.mkdir()
        e.write_bytes(b"")
    other = desk / f"{exe.stem}.appref-ms"
    other.write_text("别的程序的同名图标", encoding="utf-8")
    assert core.ensure_desktop_shortcut(exe)
    link = desk / f"{exe.stem} 2.lnk"
    assert link.exists() and other.read_text(encoding="utf-8") == "别的程序的同名图标"
    renamed = link.rename(desk / "我的录票.lnk")                     # 用户改名
    assert not core.ensure_desktop_shortcut(exe)
    assert not core.ensure_desktop_shortcut(moved)                  # 挪了位置：更新改过名的那个
    assert [p.name for p in desk.glob("*.lnk")] == ["我的录票.lnk"]
    assert str(moved).encode("utf-16-le") in renamed.read_bytes()
    (core.local_runtime().parent / "desktop-shortcut.txt").unlink()  # 位置记录丢了：也认得自己的，不多建
    assert not core.ensure_desktop_shortcut(exe) and len(list(desk.glob("*.lnk"))) == 1
    assert not core.ensure_desktop_shortcut(moved)
    renamed.unlink()                                                # 用户删掉：不再重建
    assert not core.ensure_desktop_shortcut(moved) and not list(desk.glob("*.lnk"))


def test_window_title_is_not_mistaken_for_erp():
    from quickdice_launcher import window
    assert "QuickDice ERP" not in window.TITLE and window.NAME == "QuickDice ERP 自动化助手"

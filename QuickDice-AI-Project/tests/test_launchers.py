"""Regression tests for the actual Windows cmd parser and GUI bootstrap."""
import importlib.machinery
import importlib.util
from pathlib import Path
import subprocess
import sys

import pytest

from quickdice.scanner import PROJECT_ROOT


@pytest.mark.parametrize("name", ["launch.cmd", "launch-debug.cmd", "setup.cmd", "run-tests.cmd"])
def test_windows_batch_files_have_crlf(name):
    data = (PROJECT_ROOT / name).read_bytes()
    assert not data.startswith(b"\xef\xbb\xbf"), "cmd.exe must not receive a UTF-8 BOM"
    assert b"\n" in data
    assert b"\n" not in data.replace(b"\r\n", b""), "Windows batch files must use CRLF"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows cmd.exe parser")
def test_debug_launcher_runs_from_another_working_directory(tmp_path):
    launcher = PROJECT_ROOT / "launch-debug.cmd"
    result = subprocess.run(["cmd.exe", "/d", "/c", "call", str(launcher), "--help"],
                            cwd=tmp_path, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert b"--data-dir" in result.stdout
    assert b"not recognized" not in result.stdout + result.stderr


def load_bootstrap():
    loader = importlib.machinery.SourceFileLoader("quickdice_test_bootstrap", str(PROJECT_ROOT / "scripts/launch_gui.pyw"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def test_bootstrap_reports_import_or_startup_failure(monkeypatch, tmp_path):
    import quickdice.app
    bootstrap = load_bootstrap()
    monkeypatch.setattr(bootstrap, "STARTUP_LOG", tmp_path / "logs/startup.log")
    messages = []
    monkeypatch.setattr(bootstrap, "show_error", messages.append)
    def fail():
        raise RuntimeError("synthetic startup failure")
    monkeypatch.setattr(quickdice.app, "main", fail)
    monkeypatch.chdir(tmp_path)
    assert bootstrap.main() == 1
    assert "synthetic startup failure" in bootstrap.STARTUP_LOG.read_text(encoding="utf-8")
    assert "synthetic startup failure" in messages[0]


def test_bootstrap_explains_existing_instance(monkeypatch, tmp_path):
    import quickdice.app
    bootstrap = load_bootstrap()
    monkeypatch.setattr(bootstrap, "STARTUP_LOG", tmp_path / "startup.log")
    monkeypatch.setattr(quickdice.app, "main", lambda: 2)
    messages = []
    monkeypatch.setattr(bootstrap, "show_error", messages.append)
    assert bootstrap.main() == 2
    assert "已有" in messages[0]

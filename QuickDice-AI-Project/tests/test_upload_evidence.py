"""2026-12-07 实测 SINV-DM-2026-24810：上传 7 次没见成功框、Inventory 关不掉，日志没有一条弹窗原文。
上传未确认时要截全屏、记下 ERP 可见窗口；留证本身出错也不能打断录票。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import erp_entry as e  # noqa: E402


class _Win:
    def __init__(self, title, klass, pid=7, enabled=True):
        self._t, self._k, self._p, self._e = title, klass, pid, enabled

    def process_id(self): return self._p
    def is_visible(self): return True
    def is_enabled(self): return self._e
    def window_text(self): return self._t
    def class_name(self): return self._k


def test_logs_erp_windows_and_survives_grab_failure(monkeypatch, tmp_path):
    logs = []
    monkeypatch.setattr(e, "log", lambda msg, *a, **k: logs.append(msg))
    monkeypatch.setattr(e, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(e, "erp_pids", lambda: {7})
    monkeypatch.setattr(e, "windows", lambda: [_Win("Inventory List to Upload", "WinForm", enabled=False),
                                               _Win("Some Error", "WindowsForms10.Window"),
                                               _Win("别的程序", "X", pid=9)])
    import PIL.ImageGrab
    monkeypatch.setattr(PIL.ImageGrab, "grab", lambda **k: (_ for _ in ()).throw(OSError("no screen")))
    e.upload_evidence("上传未确认")
    text = "\n".join(logs)
    assert "截图失败" in text
    assert "Inventory List to Upload" in text and "(禁用)" in text and "Some Error" in text
    assert "别的程序" not in text


def test_window_enumeration_error_does_not_raise(monkeypatch, tmp_path):
    monkeypatch.setattr(e, "log", lambda *a, **k: None)
    monkeypatch.setattr(e, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(e, "erp_pids", lambda: (_ for _ in ()).throw(RuntimeError("x")))
    import PIL.ImageGrab
    monkeypatch.setattr(PIL.ImageGrab, "grab", lambda **k: (_ for _ in ()).throw(OSError("no screen")))
    e.upload_evidence("重建上传未确认")

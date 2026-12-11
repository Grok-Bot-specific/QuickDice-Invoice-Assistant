"""运行环境下载安装（quickdice_launcher.runtime_setup）：不联网，用假的下载响应。"""

from __future__ import annotations

import hashlib
import io
import json
import threading
import zipfile
from pathlib import Path

import pytest

from quickdice_launcher import runtime_setup as rs


def _make_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


GOOD = {"python/python.exe": b"exe", "python/pythonw.exe": b"exew", "python/Lib/os.py": b"# os"}


def _suite(tmp_path: Path, payload: bytes, sha: str | None = None) -> Path:
    manifest = {"version": "t1", "url": "https://example.invalid/rt.zip", "file": "rt.zip",
                "size": len(payload), "sha256": sha or hashlib.sha256(payload).hexdigest()}
    (tmp_path / rs.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    return tmp_path


class FakeResp(io.BytesIO):
    def __init__(self, data: bytes, status: int = 200):
        super().__init__(data)
        self.status = status


def _opener(payload: bytes, calls: list):
    def opener(req, timeout=0):
        rng = req.get_header("Range")
        calls.append(rng)
        if rng:
            start = int(rng.split("=")[1].rstrip("-"))
            return FakeResp(payload[start:], 206)
        return FakeResp(payload, 200)
    return opener


def test_install_downloads_verifies_extracts(tmp_path):
    payload = _make_zip(GOOD)
    root = _suite(tmp_path, payload)
    seen = []
    final = rs.install(root, lambda phase, d, t: seen.append(phase), opener=_opener(payload, []))
    assert final == root / "runtime" / "python"
    assert rs.installed(root)
    assert (final / "Lib" / "os.py").read_bytes() == b"# os"
    assert not (root / "runtime" / "rt.zip").exists()  # 装好就删压缩包
    assert {"download", "verify", "extract"} <= set(seen)


def test_resume_from_partial_download(tmp_path):
    payload = _make_zip(GOOD)
    root = _suite(tmp_path, payload)
    part = root / "runtime" / "rt.zip.part"
    part.parent.mkdir(parents=True)
    part.write_bytes(payload[:10])
    calls: list = []
    rs.install(root, opener=_opener(payload, calls))
    assert calls == ["bytes=10-"]
    assert rs.installed(root)


def test_bad_checksum_rejected_and_nothing_installed(tmp_path):
    payload = _make_zip(GOOD)
    root = _suite(tmp_path, payload, sha="0" * 64)
    with pytest.raises(rs.RuntimeSetupError, match="校验不通过"):
        rs.install(root, opener=_opener(payload, []))
    assert not rs.installed(root)
    assert not (root / "runtime" / "rt.zip").exists()


def test_zip_with_path_outside_python_folder_rejected(tmp_path):
    payload = _make_zip({**GOOD, "evil.txt": b"x"})
    root = _suite(tmp_path, payload)
    with pytest.raises(rs.RuntimeSetupError, match="结构不对"):
        rs.install(root, opener=_opener(payload, []))
    assert not rs.installed(root)


def test_cancel_keeps_partial_for_next_time(tmp_path):
    payload = _make_zip(GOOD)
    root = _suite(tmp_path, payload)
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(rs.RuntimeSetupError, match="取消"):
        rs.install(root, cancel=cancel, opener=_opener(payload, []))
    assert (root / "runtime" / "rt.zip.part").exists()
    assert not rs.installed(root)


def test_missing_manifest_message_is_chinese(tmp_path):
    with pytest.raises(rs.RuntimeSetupError, match="找不到"):
        rs.load_manifest(tmp_path)


def test_manifest_in_repo_is_complete():
    root = Path(__file__).resolve().parents[2]
    m = rs.load_manifest(root)
    assert m.url.startswith("https://github.com/") and m.url.endswith(m.file)
    assert m.size > 100 * 1024 * 1024 and len(m.sha256) == 64

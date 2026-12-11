"""安全文件写入与路径工具（兼容 NTFS 与 exFAT，不固定盘符）。"""
from __future__ import annotations

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
# 三个项目放在同一个上级文件夹（如 E:\QuickDice ERP Solutions）里，默认按相对位置找另外两个项目
SUITE_ROOT = PROJECT_ROOT.parent
DEFAULT_REUSE_PROJECT = Path(os.environ.get("QUICKDICE_BASE_PROJECT") or SUITE_ROOT / "QuickDice-AI-Project")
DEFAULT_INSPECT_PROJECT = Path(os.environ.get("QUICKDICE_INSPECT_PROJECT") or SUITE_ROOT / "QuickDice-AI-inspect")
DEFAULT_CONFIG_DIR = PROJECT_ROOT / "data"
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "output"


def atomic_write_bytes(path: Path | str, data: bytes) -> bool:
    """原子写入二进制文件（先写临时文件再替换，兼容 exFAT 覆写限制）。"""
    p = Path(path)
    tmp = p.with_suffix(p.suffix + ".tmp")
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_bytes(data)
        if p.exists():
            try:
                p.unlink()
            except OSError:
                pass
        tmp.replace(p)
        return True
    except OSError:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        return False


def atomic_write_text(path: Path | str, text: str) -> bool:
    """原子写入 UTF-8 文本文件。"""
    return atomic_write_bytes(path, text.encode("utf-8"))


def append_text(path: Path | str, text: str) -> bool:
    """安全追加文本（底层走 os.open O_APPEND，兼容 exFAT）。"""
    p = Path(path)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o666)
    except OSError:
        return False
    try:
        os.write(fd, text.encode("utf-8"))
        return True
    except OSError:
        return False
    finally:
        try:
            os.close(fd)
        except OSError:
            pass

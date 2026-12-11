"""方向矫正覆盖原件后的指纹对照（用户 2026-12-05：矫正后不另存 corrected\\ 文件夹，直接替换原 PDF，名字不变）。

识别结果、识别台账、生成录入数据都按 PDF 内容的 SHA-256 认票。原件被转正后内容变了、指纹也变了，
不做对照就会：刷新清单时在发票目录里找不到这张票（当成不在当前路径，从清单消失）；
点 AI 识别时当成新票重新识别、重复花钱。

这里记 {转正后的指纹: 原件指纹}，算文件指纹的地方（batch_manifest.digest、recognition_ledger._file_sha）
统一经 resolve() 换回原件指纹，下游照旧对得上。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path

from .paths import DATA_DIR, atomic_write_text

ALIAS_FILE = DATA_DIR / "orient-alias.json"
_CACHE: dict = {"stamp": None, "map": {}}


def _load() -> dict[str, str]:
    try:
        stamp = ALIAS_FILE.stat().st_mtime
    except OSError:
        return {}
    if _CACHE["stamp"] != stamp:
        try:
            data = json.loads(ALIAS_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        _CACHE.update(stamp=stamp, map=data if isinstance(data, dict) else {})
    return _CACHE["map"]


def resolve(sha: str) -> str:
    """转正过的文件指纹 → 原件指纹；没转正过的原样返回。"""
    seen = set()
    mapping = _load()
    while sha in mapping and sha not in seen:      # 同一张票转过两次也能追到最初的原件
        seen.add(sha)
        sha = mapping[sha]
    return sha


def record(new_sha: str, original_sha: str) -> None:
    if not new_sha or not original_sha or new_sha == original_sha:
        return
    mapping = dict(_load())
    mapping[new_sha] = resolve(original_sha)
    if atomic_write_text(ALIAS_FILE, json.dumps(mapping, ensure_ascii=False, indent=1)):
        _CACHE["stamp"] = None


def _sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def replace_with_corrected(src: Path, corrected: Path) -> str:
    """用转正后的文件替换原件（同名同位置），并登记指纹对照。返回原件指纹。

    先在原件旁边换名腾位，替换成功后再删旧件；替换失败就把原件放回去，原件绝不丢。"""
    src, corrected = Path(src), Path(corrected)
    original = resolve(_sha(src))
    new_sha = _sha(corrected)
    backup = src.with_name(src.name + ".orient-old")
    os.replace(src, backup)
    try:
        try:
            os.replace(corrected, src)
        except OSError:
            shutil.copyfile(corrected, src)          # 临时目录和发票不在同一个盘时 os.replace 会失败
            corrected.unlink(missing_ok=True)
    except Exception:
        os.replace(backup, src)
        raise
    record(new_sha, original)
    backup.unlink(missing_ok=True)
    return original

"""启动时清掉过期识别缓存。功能不变，只是别让缓存无限涨。

2026-11-22 用户反馈应用占 6GB。真正的大头是发票 PDF 和 .venv（不能动），
能清的就是识别缓存的响应快照，放在这里按天数回收。

N22（2026-11-22 观察中发现）：原来连 `*.extraction.json`（识别结果本身）和 `*.export-projection.json`
也按 7 天删。注释里说「后果只是重新识别一次」，但有了识别台账（R-03）以后，台账记着「已识别」会直接跳过，
不会再识别——识别完 7 天还没录的票就从待录清单里消失、也找不回来（钱白花）。
现在只清**原始响应快照** `*.response.json.gz`（体积大、录入用不到）；识别结果与复验投影一律保留。
"""
from __future__ import annotations

import time
from pathlib import Path

# 只清原始响应快照；识别结果（*.extraction.json）是生成录入数据的唯一来源，绝不自动删除
CACHE_PATTERNS = ("*.response.json.gz",)


def purge_old_caches(root: Path | str, days: int = 7) -> int:
    """删掉 N 天没动过的原始响应快照，返回删除文件数。识别结果不在清理范围内。"""
    cutoff = time.time() - days * 86400
    removed = 0
    for pattern in CACHE_PATTERNS:
        for path in Path(root).rglob(pattern):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
                    removed += 1
            except OSError:
                continue
    return removed


MARKED = r"^[^=]*PUR-\d{4}-\d{4,}=\d{3,4}=.+$"   # 用户录完改名的格式：凭证号=月日=票号


def prune_recognition_data(output_root: Path | str, company_id, invoice_root: Path | str | None,
                           company_name: str = "") -> dict:
    """只保留「当前发票路径里还没改名（待录）」的票的最新一份识别结果，其余全删（2026-11-22 用户要求）。

    用户原话：不要存那么多上上次的识别数据，越用越卡；只留上一批的识别当核验。换了路径后再识别时，
    没在当前路径里找到的票、或已被用户改成 `PUR-…=月日=票号.pdf`（= 已核实为真实票）的票，数据都可删。

    保留：待录 PDF 的最新一份**正式识别** extraction.json + 它的复验旁注 .review.json + 原始响应。
    删除：其他票的识别结果；同一张票的旧版本；复验 / 定向复查的副本；没人引用的复查投影；删空的批次目录。
    同步：被删掉数据的 PDF 从识别台账里移除——否则以后换回旧路径，台账说「已识别」直接跳过，数据却已没了。
    invoice_root 为空或不存在时什么都不删（拿不准哪些是待录票，宁可不删）。
    """
    import hashlib
    import json
    import re
    import shutil

    stats = {"kept": 0, "removed_files": 0, "removed_dirs": 0, "forgotten": 0}
    if not invoice_root or not Path(str(invoice_root)).is_dir():
        return stats
    from .recognition_ledger import _file_sha, forget, recognized_shas
    marked = re.compile(MARKED, re.IGNORECASE)
    pending: set[str] = set()
    for pdf in Path(str(invoice_root)).rglob("*.pdf"):
        if "corrected" in pdf.parts or marked.match(pdf.stem):
            continue
        try:
            pending.add(_file_sha(pdf))
        except OSError:
            continue
    base = Path(output_root) / ("company-" + hashlib.sha256(str(company_id).encode()).hexdigest()[:16]) / "phase2ba3-ai"
    if not base.is_dir():
        return stats

    def fingerprint(batch_dir: Path) -> str:
        try:
            return str(json.loads((batch_dir / "batch.json").read_text(encoding="utf-8")).get("rule_fingerprint") or "")
        except (OSError, ValueError):
            return ""

    newest: dict[str, tuple[float, Path]] = {}
    all_extractions: list[tuple[Path, str]] = []
    for path in base.glob("*/*.extraction.json"):
        try:
            sha = str((json.loads(path.read_text(encoding="utf-8")).get("candidate") or {}).get("sha256") or "")
            mtime = path.stat().st_mtime
        except (OSError, ValueError):
            continue
        all_extractions.append((path, sha))
        fp = fingerprint(path.parent)
        from .erp.entrydata import is_auxiliary_fingerprint
        if sha in pending and not is_auxiliary_fingerprint(fp):   # 复验 / 复查 / 票号核对只作比对，不保留
            if sha not in newest or mtime > newest[sha][0]:
                newest[sha] = (mtime, path)
    keep = {p for _m, p in newest.values()}
    stats["kept"] = len(keep)
    # R-84：保留的正式结果若在复验旁注里指定了 use_result（模糊票放大复读被采用），那份放大复读结果也要留；
    # 2026-11-26 实测：它按「复验副本」被删，生成数据时找不到，修好的 VAT 又变回错号
    for main in list(keep):
        review = main.with_name(main.name[:-len(".extraction.json")] + ".review.json")
        try:
            use = str(json.loads(review.read_text(encoding="utf-8")).get("use_result") or "")
        except (OSError, ValueError):
            use = ""
        if use and Path(use).is_file():
            keep.add(Path(use))
    removed_shas: set[str] = set()
    for path, sha in all_extractions:
        if path in keep:
            continue
        stem = path.name[:-len(".extraction.json")]
        for sibling in (path, path.with_name(stem + ".review.json"), path.with_name(stem + ".response.json.gz")):
            try:
                if sibling.exists():
                    sibling.unlink()
                    stats["removed_files"] += 1
            except OSError:
                pass
        if sha and sha not in pending:
            removed_shas.add(sha)
    kept_names = {str(p) for p in keep}
    for proj in base.glob("*/*.export-projection.json"):
        try:
            sources = json.loads(proj.read_text(encoding="utf-8")).get("source_results") or []
        except (OSError, ValueError):
            sources = []
        if not any(str(s) in kept_names for s in sources):
            try:
                proj.unlink()
                stats["removed_files"] += 1
            except OSError:
                pass
    for batch_dir in [d for d in base.iterdir() if d.is_dir()]:
        if not any(batch_dir.glob("*.extraction.json")):
            shutil.rmtree(batch_dir, ignore_errors=True)
            stats["removed_dirs"] += 1
    if removed_shas:
        known = recognized_shas(company_name or None)
        for sha in removed_shas & known:
            forget(sha, company_name or None)
            stats["forgotten"] += 1
    return stats


if __name__ == "__main__":
    import os
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        fresh = base / "fresh.response.json.gz"
        stale = base / "stale.response.json.gz"
        result = base / "old.extraction.json"
        for p in (fresh, stale, result):
            p.write_bytes(b"x")
        old = time.time() - 10 * 86400
        os.utime(stale, (old, old))
        os.utime(result, (old, old))
        assert purge_old_caches(base, days=7) == 1, "应只删过期的响应快照"
        assert fresh.exists() and not stale.exists(), "新鲜文件必须保留"
        assert result.exists(), "识别结果绝不能被清理（N22）"
    print("cleanup self-check ok")

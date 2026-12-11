"""已识别发票台账：按 PDF SHA 记住哪些票识别成功，扫到就不再重复烧模型。

为什么单独记一份：`latest.json` 是"本批"索引，换目录/换批次就没了；
用户要的是"这张文件已经识别过"这个事实长期留在应用里，下次扫描直接跳过。

标记不是改 PDF 文件名（会破坏 source_pdf 与附件路径），而是按内容 SHA 记账，
文件改名/移动都不影响判断。

台账按公司名分开（2026-11-22 用户要求）：`company` 传公司名（或设 QUICKDICE_COMPANY），
文件在 data/companies/<公司>/recognized-invoices.json；旧的全局文件第一次用时迁给当前公司。
不传公司名时仍读写全局 LEDGER（兼容老调用 / 测试）。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path

from .paths import DATA_DIR, atomic_write_text, company_file, current_company_name

LEDGER = DATA_DIR / "recognized-invoices.json"


def ledger_path(company: str | None = None) -> Path:
    return company_file(LEDGER, current_company_name(company))


def load(company: str | None = None) -> dict:
    path = ledger_path(company)
    if not path.is_file():
        return {"version": 1, "items": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"version": 1, "items": {}}
    if not isinstance(data, dict):
        return {"version": 1, "items": {}}
    data.setdefault("version", 1)
    items = data.get("items")
    data["items"] = items if isinstance(items, dict) else {}
    return data


def _save(data: dict, company: str | None) -> None:
    atomic_write_text(ledger_path(company), json.dumps(data, ensure_ascii=False, indent=2))


def recognized_shas(company: str | None = None) -> set[str]:
    """已经识别成功（有可用结果）的 PDF SHA 集合。"""
    return set(load(company)["items"].keys())


def mark(sha256: str, invoice_no: str = "", status: str = "generated", company: str | None = None) -> None:
    if not sha256:
        return
    data = load(company)
    data["items"][str(sha256)] = {
        "invoice_no": (invoice_no or "").strip(),
        "status": status,
        "at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
    }
    _save(data, company)


def mark_many(items: dict[str, str], status: str = "backfilled", company: str | None = None) -> int:
    """批量登记 {sha: 票号}，已在台账的不动。返回新增条数（一次写盘）。"""
    data = load(company)
    added = 0
    now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    for sha, invoice_no in items.items():
        if sha and sha not in data["items"]:
            data["items"][sha] = {"invoice_no": (invoice_no or "").strip(), "status": status, "at": now}
            added += 1
    if added:
        _save(data, company)
    return added


def forget(sha256: str, company: str | None = None) -> None:
    data = load(company)
    if str(sha256) in data["items"]:
        data["items"].pop(str(sha256), None)
        _save(data, company)


def existing_results(output_root: Path | str, company_id: object) -> dict[str, str]:
    """该公司输出目录里已经有识别结果（extraction.json）的 PDF：{sha: 票号}。

    N4（2026-11-22 实测）：20 张票都有识别结果，台账里却只有 2 张——台账是后来才加的，
    早先批次没登记。结果在、台账缺，就会被当成"没识别过"再花一次钱。这里按结果补登记。
    """
    base = Path(output_root) / ("company-" + hashlib.sha256(str(company_id).encode()).hexdigest()[:16])
    found: dict[str, str] = {}
    for path in base.glob("phase2ba3-ai/**/*.extraction.json"):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        sha = str((doc.get("candidate") or {}).get("sha256") or "")
        info = (doc.get("original_model_output") or {}).get("invoice_info") or {}
        if sha and info.get("supplier_invoice_no"):
            found[sha] = str(info.get("supplier_invoice_no"))
    return found


def result_shas(output_root: Path | str, company_id: object) -> set[str]:
    """该公司输出目录里确实还有识别结果文件的 PDF SHA（不管票号读没读到）。
    「台账说已识别」必须配合它用：结果文件被清掉的票要重新识别（2026-11-23 实测 5 张悄悄消失）。"""
    base = Path(output_root) / ("company-" + hashlib.sha256(str(company_id).encode()).hexdigest()[:16])
    found: set[str] = set()
    for path in base.glob("phase2ba3-ai/**/*.extraction.json"):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        sha = str((doc.get("candidate") or {}).get("sha256") or "")
        if sha:
            found.add(sha)
    return found


_SHA_CACHE: dict[tuple[str, int, float], str] = {}


def _file_sha(pdf: Path) -> str:
    """按 (路径, 大小, 修改时间) 缓存哈希：同一文件不重复读（N8）。"""
    st = pdf.stat()
    key = (str(pdf), st.st_size, st.st_mtime)
    sha = _SHA_CACHE.get(key)
    if sha is None:
        # 方向矫正替换过原件的，换回原件指纹，识别结果和清单照旧对得上（2026-12-05，见 orient_alias）
        from .orient_alias import resolve
        sha = resolve(hashlib.sha256(pdf.read_bytes()).hexdigest())
        _SHA_CACHE[key] = sha
    return sha


def coverage(invoice_root: Path | str, company: str | None = None) -> tuple[int, int]:
    """发票目录里有多少张 PDF 已在台账：(已识别, 总数)。用于决定按钮是「AI 识别」还是「再次识别」。

    目录为空串时不能当成当前目录（Path("") 是 cwd，会把整个项目的 PDF 都算一遍，N8）。
    """
    if not str(invoice_root or "").strip():
        return 0, 0
    root = Path(invoice_root)
    if not root.is_dir():
        return 0, 0
    import re
    marked = re.compile(r"^[^=]*PUR-\d{4}-\d{4,}=\d{3,4}=.+$", re.IGNORECASE)
    done_set = recognized_shas(company)
    total = done = 0
    for pdf in root.rglob("*.pdf"):
        # 已改名为 PUR-…（已录）的票不算待识别（用户习惯：录完就改名）
        if "corrected" in pdf.parts or marked.match(pdf.stem):
            continue
        try:
            sha = _file_sha(pdf)
        except OSError:
            total += 1
            continue
        if sha not in done_set and _is_long(pdf):
            # ≥20 页的长票识别时本来就跳过、交给人工（R-44）。算进总数的话覆盖率永远差一张：
            # 按钮显示「再次识别」，点了却只识别没识别过的票（2026-11-24 实测 21 张全被跳过）
            continue
        total += 1
        if sha in done_set:
            done += 1
    return done, total


_LONG_CACHE: dict[tuple[str, int, float], bool] = {}


def _is_long(pdf: Path, pages: int = 20) -> bool:
    st = pdf.stat()
    key = (str(pdf), st.st_size, st.st_mtime)
    if key not in _LONG_CACHE:
        try:
            import pymupdf
            with pymupdf.open(pdf) as doc:
                _LONG_CACHE[key] = len(doc) >= pages
        except Exception:
            _LONG_CACHE[key] = False
    return _LONG_CACHE[key]

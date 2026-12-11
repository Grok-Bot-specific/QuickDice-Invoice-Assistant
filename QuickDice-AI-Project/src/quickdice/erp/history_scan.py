"""历史发票目录扫描：从"已录"文件命名里提取票号与凭证号。

现场命名规则（用户 2026-11-19 提供，`第三季度采购` 下 3020 个 PDF 实测 2496 个符合）：
    PUR-2026-018787=0909=INV-000153.pdf
    └─凭证号──────┘ └日期┘ └─供应商发票号─┘

未录的文件保持原始命名：`127 2026-10-27.pdf`（票号 日期）。

判定顺序（强证据优先）：
1. 文件名里有 PUR-YYYY-NNNNNN  → 已录，凭证号即证据
2. 所在目录名含「录入完成 / 已录 / 已处理」→ 整个目录视为已录
3. 其余 → 未录（不进台账）

注意：不同客户命名习惯不同，用户明确说"别人的可能会直接标 已录 两个字"，
所以目录关键词表和文件名关键词都要留可配。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

# 目录名里出现这些字样，整目录视为已录
DONE_DIR_KEYWORDS = ("录入完成", "已录", "已处理", "已入账", "录入完毕", "已编号")

# 文件名里的凭证号
VOUCHER_RE = re.compile(r"(PUR-\d{4}-\d{4,})", re.IGNORECASE)

# 文件名形如 `PUR-xxx=0909=票号` 时拆成三段
MARKED_RE = re.compile(r"^[^=]*(PUR-\d{4}-\d{4,})=(\d{3,4})=(.+)$", re.IGNORECASE)

# 同事的命名：`2049——05-2026 - 20261025.pdf`（序号——票号-YYYYMMDD）
# 序号 4 位，分隔符是中文双破折号，末尾 8 位日期；票号里可能含 # _ 空格 -
DASHED_RE = re.compile(r"^(\d{3,5})——(.+?)[\s\-]*(\d{8})$")

# `票号 日期` 这种原始命名：取日期前面那段当票号
PLAIN_RE = re.compile(r"^(.*?)[\s_]+(\d{4}[-.]\d{1,2}[-.]\d{1,2})$")

# 票号归一化时要剥掉的噪声（实现已迁到 naming_rules，这里保留别名兼容老调用）
NOISE_RE = re.compile(r"[#＃\s]+|（[^）]*）|\([^)]*\)")


def normalize_invoice_no(text: str) -> str:
    """票号归一化（转发到 naming_rules，保持旧调用点可用）。"""
    from .naming_rules import normalize_invoice_no as _norm
    return _norm(text)


def parse_pdf(path: Path) -> dict | None:
    """解析单个 PDF 的命名。

    实际匹配交给 naming_rules（内置三种 + 本机学到的），这里只补文件路径信息。
    支持三种已知习惯：
      1. `PUR-2026-018787=0909=INV-000153.pdf`  → 凭证号 + 日期 + 票号
      2. `2049——05-2026 - 20261025.pdf`         → 序号 + 票号 + 日期（同事的习惯）
      3. `127 2026-10-27.pdf`                   → 票号 + 日期（未处理）
    未识别的命名退回"整个文件名当票号"，与旧行为一致。
    """
    from . import naming_rules

    if path.name.startswith("._"):
        return None
    parsed = naming_rules.try_parse(path.stem)
    if parsed is None:
        parsed = {
            "invoice_no": naming_rules.normalize_invoice_no(path.stem),
            "voucher_no": "",
            "invoice_date": "",
            "serial": "",
            "matched_rule": "fallback",
            "matched_note": "",
        }
    if not parsed.get("invoice_no"):
        return None
    parsed["source_pdf"] = str(path)
    parsed["file_name"] = path.name
    return parsed


def _dir_is_done(path: Path, root: Path) -> bool:
    """所在目录（相对 root 的任一层）名字里带"已录"类关键词。"""
    try:
        rel = path.relative_to(root)
    except ValueError:
        rel = path
    for part in rel.parts[:-1]:
        if any(k in part for k in DONE_DIR_KEYWORDS):
            return True
    return False


def scan(roots, done_dirs_only: bool = False) -> dict:
    """扫描历史目录，返回 {entries, stats}。

    entries 只放**已录**的（有凭证号，或位于"录入完成"目录下）。
    done_dirs_only=True 时只认目录关键词，不解析文件名（更严格，漏报少但误报也少）。
    """
    root_list = []
    for r in roots or []:
        p = Path(r)
        if p.is_dir():
            root_list.append(p)
    entries: list[dict] = []
    seen: set[tuple[str, str]] = set()
    stats = {"roots": len(root_list), "pdfs": 0, "entered": 0,
             "by_voucher": 0, "by_dir": 0, "skipped": 0}
    for root in root_list:
        try:
            pdfs = list(root.rglob("*.pdf"))
        except OSError:
            continue
        for pdf in pdfs:
            stats["pdfs"] += 1
            parsed = parse_pdf(pdf)
            if parsed is None:
                stats["skipped"] += 1
                continue
            done_dir = _dir_is_done(pdf, root)
            if done_dirs_only and not done_dir:
                stats["skipped"] += 1
                continue
            if not parsed["voucher_no"] and not done_dir:
                stats["skipped"] += 1
                continue
            key = (parsed["invoice_no"], parsed["voucher_no"])
            if key in seen:
                continue
            seen.add(key)
            parsed["evidence"] = "voucher" if parsed["voucher_no"] else "done_dir"
            parsed["root"] = str(root)
            stats["entered"] += 1
            stats["by_voucher" if parsed["voucher_no"] else "by_dir"] += 1
            entries.append(parsed)
    return {"entries": entries, "stats": stats}


def main(argv=None) -> int:
    """CLI 验证用：python -m quickdice.erp.history_scan <目录> [<目录>...]"""
    import sys
    args = list(argv or sys.argv[1:])
    if not args:
        print("用法: python -m quickdice.erp.history_scan <历史目录> [更多目录...]")
        return 2
    result = scan(args)
    print(json.dumps(result["stats"], ensure_ascii=False, indent=2))
    for e in result["entries"][:8]:
        print(f"  {e['voucher_no'] or '(无凭证号)':22} {e['invoice_no'][:30]:32} {e['evidence']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

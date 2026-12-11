"""整批录完后，把没录进去的 PDF 挪到同名子文件夹加 (n) 的新文件夹（用户 2026-12-05 要求，R-97）。

为什么：录好的票改名成「PUR-凭证号=月日=票号.pdf」后按凭证号排得整整齐齐，没录的混在中间打乱顺序。

规则（用户逐条确认）：
- 只在整批正常跑完时挪（跑批记录 completed=True）；中途停下的不挪，剩下的票还没跑到。
- 放在同一个根文件夹里，跟原子文件夹并排：`根/Cost center/x.pdf` → `根/Cost center(1)/x.pdf`；
  `(1)` 已存在就用 `(2)`、`(3)`…。多层子文件夹只给第一层加后缀，下面照原样。
- 剪切（挪走），不是复制。
- 疑似重复的票在文件名后加「（疑似重复）」。不写凭证号：文件名里出现 PUR-… 会被清单当成已录藏起来。
- 直接放在根文件夹下的 PDF 不挪（用户：不需要建「未录入」子文件夹）。
- 已经挪进 `xxx(n)` 的不再挪第二次（同级还有同名不带后缀的文件夹才算）。
"""
from __future__ import annotations

import re
from pathlib import Path

from .cleanup import MARKED

DUP_TAG = "（疑似重复）"
_SUFFIX = re.compile(r"^(?P<base>.+)\((?P<n>\d+)\)$")


def _is_extracted_dir(folder: Path) -> bool:
    m = _SUFFIX.match(folder.name)
    return bool(m and (folder.parent / m.group("base")).is_dir())


def _free_dir(root: Path, name: str, taken: set[str]) -> Path:
    n = 1
    while True:
        cand = root / f"{name}({n})"
        if not cand.exists() and cand.name not in taken:
            return cand
        n += 1


def _free_file(target: Path, planned: set[str]) -> Path:
    if not target.exists() and str(target).lower() not in planned:
        return target
    n = 1
    while True:
        cand = target.with_name(f"{target.stem}({n}){target.suffix}")
        if not cand.exists() and str(cand).lower() not in planned:
            return cand
        n += 1


def plan_moves(root: Path | str, keep: set[str] | None = None,
               duplicates: set[str] | None = None) -> list[tuple[Path, Path]]:
    """算出要挪的 (原路径, 新路径)。

    keep        本批录成功但还没改名的 PDF 路径（用户关了改名弹窗），这些不算没录
    duplicates  疑似重复票的 PDF 路径，新文件名加「（疑似重复）」
    """
    root = Path(root)
    if not root.is_dir():
        return []
    keep_set = {str(Path(p)).lower() for p in keep or ()}
    dup_set = {str(Path(p)).lower() for p in duplicates or ()}
    marked = re.compile(MARKED, re.I)
    by_top: dict[str, list[Path]] = {}
    for pdf in sorted(root.rglob("*")):
        if not pdf.is_file() or pdf.suffix.lower() != ".pdf":
            continue
        rel = pdf.relative_to(root)
        if len(rel.parts) < 2:
            continue                                   # 直接在根文件夹下：不挪
        top = root / rel.parts[0]
        if _is_extracted_dir(top):
            continue                                   # 已经挪出来过
        if marked.match(pdf.stem) or str(pdf).lower() in keep_set:
            continue                                   # 已录
        by_top.setdefault(rel.parts[0], []).append(pdf)
    plan: list[tuple[Path, Path]] = []
    taken: set[str] = set()
    planned: set[str] = set()
    for top_name, files in by_top.items():
        dest_top = _free_dir(root, top_name, taken)
        taken.add(dest_top.name)
        for pdf in files:
            rel = pdf.relative_to(root / top_name)
            name = pdf.name
            if str(pdf).lower() in dup_set and DUP_TAG not in pdf.stem:
                name = f"{pdf.stem}{DUP_TAG}{pdf.suffix}"
            target = _free_file(dest_top / rel.parent / name, planned)
            planned.add(str(target).lower())
            plan.append((pdf, target))
    return plan


def apply_moves(plan: list[tuple[Path, Path]]) -> list[tuple[Path, Path, str]]:
    """逐个挪，返回 (原路径, 新路径, 错误说明；成功为空)。单个失败不影响其他。"""
    done = []
    for src, dst in plan:
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            src.rename(dst)
            done.append((src, dst, ""))
        except OSError as exc:
            done.append((src, dst, f"{type(exc).__name__}: {exc}"))
    return done


def from_batch(root: Path | str, record: dict, rows: dict,
               entered: set[str] | None = None) -> tuple[list[tuple[Path, Path]], str]:
    """按跑批记录算挪动计划。返回 (计划, 不挪的原因；要挪时为空)。

    entered  已录台账里登记过的 PDF 路径：前几批录成功、还没改名的票也算已录，不能当成没录挪走
    """
    if not record.get("completed"):
        return [], "本批没有正常跑完（中途停下或被终止），剩下的票还没跑到，先不挪"
    keep, dups = set(entered or ()), set()
    for res in record.get("results") or []:
        src = str((rows.get(res.get("invoice")) or {}).get("source_pdf") or "")
        if not src:
            continue
        if res.get("ok"):
            keep.add(src)
        elif str(res.get("error") or "").startswith("DUPLICATE"):
            dups.add(src)
    dups -= {k for k in keep}
    return plan_moves(root, keep=keep, duplicates=dups), ""


def entered_paths(ledger_data: dict) -> set[str]:
    """已录台账里每条记录的 source_pdf。"""
    return {str(e.get("source_pdf")) for e in ledger_data.get("entries") or [] if e.get("source_pdf")}

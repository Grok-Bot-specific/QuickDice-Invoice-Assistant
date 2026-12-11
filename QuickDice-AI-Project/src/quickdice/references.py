"""Strict local reference workbook reader and exact, ambiguity-aware matcher."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
import unicodedata

# openpyxl 首次导入要 3.5 秒，而台账只有生成数据时才读。放函数里导入，
# 启动时整条 dry_run -> references 链就不用背这个包袱（2026-11-22 实测启动 6.4s -> 3.9s）。
# ponytail: 延迟导入，够用；真需要启动即读台账时再挪回顶层。


def normalize(value: object) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(value or ""))).strip().casefold()


@dataclass(frozen=True)
class ReferenceRecord:
    code: str
    name: str
    vat: str = ""
    name_ar: str = ""   # 台账 Account Head (Arabic)；R-123 新建前查近似供应商要用（票面名常是阿语）


@dataclass(frozen=True)
class Match:
    query: str
    status: str
    code: str = ""
    name: str = ""
    # 多条同键命中时保留全部候选，供执行层按详情完整度择优
    candidates: tuple[str, ...] = ()

    @property
    def matched(self) -> bool:
        return self.status == "exact"


def match_exact(query: str, records: list[ReferenceRecord], *, by_vat: bool = False) -> Match:
    key = normalize(query)
    if not key:
        return Match(query, "missing")
    hits = [record for record in records if normalize(record.vat if by_vat else record.name) == key]
    if len(hits) == 1:
        return Match(query, "exact", hits[0].code, hits[0].name)
    return Match(query, "ambiguous" if hits else "unmatched")


SPECS = {
    "cost_centers": ("Cost-Centers.xlsx", ("Cost Center Code", "Cost Center")),
    "purchase_accounts": ("Purchase-Accounts.xlsx", ("Account Code", "Expenses Ledger")),
    "suppliers": ("Suppliers.xlsx", ("Account Code", "Supplier Account/Cash Account")),
}


@dataclass
class ReferenceBundle:
    cost_centers: list[ReferenceRecord] = field(default_factory=list)
    purchase_accounts: list[ReferenceRecord] = field(default_factory=list)
    suppliers: list[ReferenceRecord] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def load_references(root: Path) -> ReferenceBundle:
    """Read only the selected company folder; never merge other company subfolders."""
    bundle = ReferenceBundle()
    if not root.is_dir():
        bundle.warnings.append("参考资料目录不存在")
        return bundle
    for attr, (filename, required) in SPECS.items():
        path = root / filename
        if not path.is_file():
            bundle.warnings.append(f"缺少 {filename}，请选择当前公司对应子目录")
            continue
        from openpyxl import load_workbook
        workbook = load_workbook(path, read_only=True, data_only=True)
        try:
            sheet = workbook.worksheets[0]
            rows = sheet.iter_rows(values_only=True)
            headers = [normalize(value) for value in next(rows, ())]
            if not all(normalize(name) in headers for name in required):
                bundle.warnings.append(f"{filename}: 缺少表头 {required}")
                continue
            code_idx, name_idx = (headers.index(normalize(name)) for name in required)
            vat_idx = headers.index(normalize("SupplierVATNo")) if normalize("SupplierVATNo") in headers else None
            ar_key = normalize("Account Head (Arabic)")
            ar_idx = headers.index(ar_key) if ar_key in headers else None
            records = []
            for row in rows:
                if row[code_idx] is None or row[name_idx] is None:
                    continue
                code, name = str(row[code_idx]).strip(), str(row[name_idx]).strip()
                if normalize(code) == normalize(required[0]) or not code or not name:
                    continue
                vat = str(row[vat_idx] or "").strip() if vat_idx is not None else ""
                name_ar = str(row[ar_idx] or "").strip() if ar_idx is not None and ar_idx < len(row) else ""
                records.append(ReferenceRecord(code, name, vat, name_ar))
            setattr(bundle, attr, records)
        finally:
            workbook.close()
    return bundle

def best_match(payload: dict, records: list[ReferenceRecord]) -> Match:
    """按 VAT → 精确名称 → 名称包含 的顺序匹配供应商。

    为什么不能只用 match_exact：实测识别出的名称和台账常有细微差异——
    "Wasit Station for Sweet"（台账是 ...SWEET WATER，缺词）、
    "Eastern Readymix Concrete Company (L.L.C)"（台账是 (LLC)，点号差异）。
    只用精确匹配会把已经存在的供应商判成"新"，造成重复建档。
    VAT 是最可靠的键，所以优先。
    """
    vat = normalize(payload.get("supplier_vat_number"))
    if vat:
        hits = [r for r in records if normalize(r.vat) == vat]
        if len(hits) == 1:
            return Match(str(payload.get("supplier_vat_number")), "exact", hits[0].code, hits[0].name)
        if len(hits) > 1:
            return Match(str(payload.get("supplier_vat_number")), "ambiguous",
                         hits[0].code, hits[0].name, tuple(r.code for r in hits))
    name = normalize(payload.get("supplier_name"))
    if not name:
        return Match("", "missing")
    hits = [r for r in records if normalize(r.name) == name]
    if len(hits) == 1:
        return Match(str(payload.get("supplier_name")), "exact", hits[0].code, hits[0].name)
    if len(hits) > 1:
        return Match(str(payload.get("supplier_name")), "ambiguous",
                     hits[0].code, hits[0].name, tuple(r.code for r in hits))
    # 名称包含：识别名是台账名的子串（缺词）或反之（多词）
    loose = [r for r in records if name and (name in normalize(r.name) or normalize(r.name) in name)]
    if len(loose) == 1:
        return Match(str(payload.get("supplier_name")), "candidate", loose[0].code, loose[0].name)
    return Match(str(payload.get("supplier_name")), "unmatched")

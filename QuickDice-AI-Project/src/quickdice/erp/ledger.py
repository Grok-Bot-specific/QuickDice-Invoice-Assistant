"""已录发票台账：跨批次判断某张票是不是已经录过。

为什么需要它：用户在 9 月可能已经把 10 月的某张票录进了 ERP（提前收到票），
10 月再录一次就是重复凭证。光靠"扫历史 PDF"不够——录完的 PDF 会被移走或归档，
所以历史扫描的结果必须落盘，本应用录入的也要记。

台账位置：paths.DATA_DIR/invoice-ledger.json（R-37，E 盘；C 盘已废弃）。
E 盘 exFAT 不能直接覆盖写，save() 走「写临时文件 → 删旧 → 改名」。
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path

from .history_scan import normalize_invoice_no

from ..paths import DATA_DIR, company_file, current_company_name

DEFAULT_LEDGER = Path(os.environ.get("QUICKDICE_LEDGER") or DATA_DIR / "invoice-ledger.json")
VERSION = 1


def ledger_path(company: str | None = None) -> Path:
    """当前公司的已录台账（2026-11-22 用户要求按公司名绑定，换公司换台账）。

    QUICKDICE_LEDGER 显式指定时一律用它；否则 data/companies/<公司>/invoice-ledger.json，
    旧的全局 data/invoice-ledger.json 第一次用时迁给当前公司。不知道公司名时用全局文件（兼容）。
    """
    if os.environ.get("QUICKDICE_LEDGER"):
        return DEFAULT_LEDGER
    return company_file(DEFAULT_LEDGER, current_company_name(company))


def _resolve(path, company):
    return Path(path) if path is not None else ledger_path(company)


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def load(path: Path | str | None = None, company: str | None = None) -> dict:
    p = _resolve(path, company)
    if not p.is_file():
        return {"version": VERSION, "scanned_roots": [], "scanned_at": "", "entries": []}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"version": VERSION, "scanned_roots": [], "scanned_at": "", "entries": []}
    data.setdefault("version", VERSION)
    data.setdefault("scanned_roots", [])
    data.setdefault("scanned_at", "")
    data.setdefault("entries", [])
    return data


def save(data: dict, path: Path | str | None = None, company: str | None = None) -> Path:
    p = _resolve(path, company)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(payload, encoding="utf-8")
    # 目标文件存在时先删：exFAT 上覆盖写会 Permission denied
    if p.exists():
        try:
            p.unlink()
        except OSError:
            pass
    tmp.replace(p)
    return p


def match_key(invoice_no: str) -> str:
    """查重比较用的票号：归一化后只留字母和数字（2026-11-22 用户确认，N7）。

    识别结果常带 `/`（INV/074、2026/33077），文件名里不能有 `/`，人工改名时会写成
    INV-074 / 202633077；按原样比就漏判，重复录进 ERP。
    """
    return re.sub(r"[^0-9A-Z]", "", normalize_invoice_no(invoice_no))


def _index(entries: list[dict]) -> dict[str, list[dict]]:
    idx: dict[str, list[dict]] = {}
    for e in entries:
        key = match_key(e.get("invoice_no", ""))
        if key:
            idx.setdefault(key, []).append(e)
    return idx


def merge_history(entries: list[dict], roots: list[str], path: Path | str | None = None,
                  company: str | None = None) -> dict:
    """把一次历史扫描的结果并进台账（按 票号+凭证号 去重），并记下扫过的根目录。

    **本地文件名为准**（2026-11-22 用户要求，N6）：用户会手工录票、把测试留下的空白凭证
    补成真实票，台账里旧的登记就过时了。本次扫描里某凭证号出现在文件名上时，台账里同一凭证号、
    票号却不同的旧记录（不管来源）一律作废，挪到 `superseded` 留底，不再参与查重。
    """
    path = _resolve(path, company)
    data = load(path)
    by_voucher: dict[str, set[str]] = {}
    for e in entries:
        voucher = str(e.get("voucher_no") or "").upper()
        if voucher:
            by_voucher.setdefault(voucher, set()).add(match_key(e.get("invoice_no", "")))
    kept, superseded = [], data.setdefault("superseded", [])
    for e in data["entries"]:
        voucher = str(e.get("voucher_no") or "").upper()
        if voucher in by_voucher and match_key(e.get("invoice_no", "")) not in by_voucher[voucher]:
            superseded.append(dict(e, superseded_at=_now(),
                                   reason=f"本地文件名显示 {voucher} 属于 {sorted(by_voucher[voucher])}"))
            continue
        kept.append(e)
    dropped = len(data["entries"]) - len(kept)
    data["entries"] = kept
    existing = {(normalize_invoice_no(e.get("invoice_no", "")), e.get("voucher_no", ""))
                for e in data["entries"]}
    added = 0
    for e in entries:
        key = (normalize_invoice_no(e.get("invoice_no", "")), e.get("voucher_no", ""))
        if key in existing:
            continue
        existing.add(key)
        data["entries"].append({
            "invoice_no": key[0],
            "voucher_no": e.get("voucher_no", ""),
            "invoice_date": e.get("invoice_date", ""),
            "source_pdf": e.get("source_pdf", ""),
            "evidence": e.get("evidence", ""),
            "origin": "history",
            "recorded_at": _now(),
        })
        added += 1
    known = {str(r) for r in data["scanned_roots"]}
    for r in roots or []:
        if str(r) and str(r) not in known:
            data["scanned_roots"].append(str(r))
            known.add(str(r))
    data["scanned_at"] = _now()
    save(data, path)
    return {"added": added, "total": len(data["entries"]), "roots": data["scanned_roots"],
            "superseded": dropped}


def record_entered(invoice_no: str, voucher_no: str = "", supplier_vat: str = "",
                   supplier_name: str = "", invoice_date: str = "", total: str = "",
                   batch_month: str = "", source_pdf: str = "",
                   path: Path | str | None = None, company: str | None = None) -> dict:
    """本应用成功录入一张票后调用，写入台账。"""
    path = _resolve(path, company)
    data = load(path)
    key = (normalize_invoice_no(invoice_no), voucher_no)
    for e in data["entries"]:
        if (normalize_invoice_no(e.get("invoice_no", "")), e.get("voucher_no", "")) == key:
            e.update(recorded_at=_now(), origin="app")
            save(data, path)
            return e
    entry = {
        "invoice_no": key[0],
        "voucher_no": voucher_no,
        "supplier_vat": (supplier_vat or "").strip(),
        "supplier_name": (supplier_name or "").strip(),
        "invoice_date": invoice_date or "",
        "total": total or "",
        "batch_month": batch_month or "",
        "source_pdf": source_pdf or "",
        "evidence": "app_voucher" if voucher_no else "app",
        "origin": "app",
        "recorded_at": _now(),
    }
    data["entries"].append(entry)
    save(data, path)
    return entry


def check(invoice_no: str, supplier_vat: str = "", path: Path | str | None = None,
          company: str | None = None) -> dict:
    """查这张票是不是录过。返回 {level, hits, reason}。

    level:
      exact   —— 票号 + 供应商 VAT 都吻合，基本可以确定重复
      suspect —— 票号相同，但历史记录没有 VAT 或 VAT 不同（不同供应商可能用同一编号）
      none    —— 台账里没有
    """
    data = load(_resolve(path, company))
    norm = match_key(invoice_no)          # 忽略 / - 空格等符号（N7）
    if not norm:
        return {"level": "none", "hits": [], "reason": "票号为空"}
    hits = _index(data["entries"]).get(norm, [])
    if not hits:
        return {"level": "none", "hits": [], "reason": ""}
    # R-127（用户 2026-12-08）：供应商每张票都用同一个票号（SI-004 / 0001-4 / TCC-…-INV-14），人工对照 PDF
    # 确认过「不是同一张票」的已录凭证，登记在 data/duplicate-confirmed.json，查重时排除；别的同号凭证照样拦
    distinct = confirmed_distinct(norm)
    if distinct:
        kept = [h for h in hits if str(h.get("voucher_no") or "").upper() not in distinct]
        if not kept:
            return {"level": "none", "hits": [],
                    "reason": "人工确认与已录 " + "、".join(sorted(distinct)) + " 不是同一张票"}
        hits = kept
    vat = (supplier_vat or "").strip()
    if vat:
        exact = [h for h in hits if (h.get("supplier_vat") or "").strip() == vat]
        if exact:
            return {"level": "exact", "hits": exact, "reason": "票号与供应商 VAT 均吻合"}
        # N5（用户 2026-12-07：「要看票面、发票号」）：台账没记 VAT 的旧记录，读旧票 PDF 上的二维码卖方 VAT；
        # 新旧票卖方明显不是一家（不是读错一两位）= 撞号，不算重复。
        # 实测 1124-1130：5、151、164、204、2342 五张全是别家供应商的同号票，被当疑似重复拦下。
        roots = [str(r) for r in data.get("scanned_roots") or []]
        same = [h for h in hits if not _other_supplier(h, vat, roots)]
        if not same:
            return {"level": "none", "hits": [],
                    "reason": "票号相同但新旧票面卖方 VAT 不同（撞号）：" + "、".join(
                        str(h.get("voucher_no") or h.get("invoice_no")) for h in hits)}
        hits = same
    return {"level": "suspect", "hits": hits, "reason": "票号相同，供应商未确认"}


CONFIRMED_DISTINCT_FILE = "duplicate-confirmed.json"


def confirmed_distinct(norm_key: str, path: Path | str | None = None) -> set[str]:
    """人工确认「票号相同但不是同一张票」的已录凭证号集合（大写）。

    文件格式：{"<票号>": {"distinct_from": ["PUR-…"], "依据": "…"}}，票号按 match_key 比较。
    """
    file = Path(path) if path else DATA_DIR / CONFIRMED_DISTINCT_FILE
    if not file.is_file():
        return set()
    try:
        raw = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    out: set[str] = set()
    for inv, item in (raw.items() if isinstance(raw, dict) else []):
        if match_key(inv) == norm_key and isinstance(item, dict):
            out |= {str(v).strip().upper() for v in item.get("distinct_from") or [] if str(v).strip()}
    return out


def _locate(source_pdf: str, roots: list[str] | None = None) -> str:
    """旧票 PDF 的当前位置：记录的路径还在就用它；文件夹改过名（如「10月份」→「10月份 - 录入完成」，
    实测 164 / 2342）就按文件名到历史扫描目录里找，只认唯一一个同名文件。"""
    path = Path(str(source_pdf or ""))
    if not path.name:
        return ""
    if path.is_file():
        return str(path)
    found = []
    for root in roots or []:
        try:
            found += [p for p in Path(root).rglob(path.name) if p.is_file()]
        except OSError:
            continue
    return str(found[0]) if len(found) == 1 else ""


def _face_vat(source_pdf: str, roots: list[str] | None = None) -> str:
    """旧票 PDF 上 ZATCA 二维码的卖方 VAT；文件找不到、没码、解不出都返回空串（按原规则当疑似重复）。"""
    source_pdf = _locate(source_pdf, roots)
    if not source_pdf:
        return ""
    try:
        from .. import zatca_qr
        cache_file = DATA_DIR / "zatca-qr-cache.json"
        cache = zatca_qr.load_cache(cache_file)
        before = len(cache)
        result = zatca_qr.check(source_pdf, cache=cache)
        if len(cache) != before:
            from ..paths import atomic_write_text
            atomic_write_text(cache_file, json.dumps(cache, ensure_ascii=False, indent=1))
        if result.get("status") != "ok":
            return ""
        return re.sub(r"\D", "", str((result.get("fields") or {}).get("seller_vat") or ""))
    except Exception:
        return ""


def _other_supplier(hit: dict, vat: str, roots: list[str] | None = None) -> bool:
    """这条旧记录能否确定是另一家供应商：旧 VAT（台账记的，没有就读旧票二维码）与新票 VAT 差别大。
    只差三位以内的按「可能读错」处理，不排除（2341 实测模型把 3106567… 读成 3106557…，只差 1 位）。
    实测 5 对撞号票的 VAT 相差 7~10 位。"""
    new = re.sub(r"\D", "", vat or "")
    old = re.sub(r"\D", "", str(hit.get("supplier_vat") or "")) or _face_vat(hit.get("source_pdf", ""), roots)
    if len(new) != 15 or len(old) != 15:
        return False
    return sum(a != b for a, b in zip(new, old)) > 3


def check_batch(invoices: list[dict], path: Path | str | None = None,
                company: str | None = None) -> list[dict]:
    """批量检查。invoices 每项需含 invoice_no，可选 supplier_vat。"""
    out = []
    path = _resolve(path, company)
    for inv in invoices:
        r = check(inv.get("invoice_no", ""), inv.get("supplier_vat", ""), path)
        if r["level"] != "none":
            out.append({"invoice": inv, **r})
    return out

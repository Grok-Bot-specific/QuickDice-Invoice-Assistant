"""原发票扫描与 9 项「标准答案（InvoiceExpected）」生成。

优先复用 QuickDice-AI-Project 的 ERP-ENTRY-DATA.json 与 QuickDice-AI-inspect 的 pdf-cache，
命中则 0 费用秒过。
"""
from __future__ import annotations

from datetime import datetime
import hashlib
from pathlib import Path
import re
from typing import Any

from .bridge import QuickDiceBridge
from .config import ReleaseConfig
from .models import InvoiceExpected
from .orientation import ensure_upright_pdf
from .voucher_parser import parse_invoice_filename

EXCLUDED_DIRS = {"corrected", "output", "outputs", "preflight", "_archive", ".git", "__pycache__"}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def scan_invoice_pdfs(invoices_dir: Path | str) -> list[Path]:
    """递归扫描原发票 PDF，按 (父文件夹名, 文件名) 升序排列。"""
    root = Path(invoices_dir)
    if not root.is_dir():
        return []
    found: list[Path] = []
    for p in root.rglob("*"):
        if not p.is_file() or p.suffix.lower() != ".pdf":
            continue
        if p.name.startswith("._"):
            continue
        parts = {part.lower() for part in p.relative_to(root).parts[:-1]}
        if parts & EXCLUDED_DIRS:
            continue
        found.append(p)
    found.sort(key=lambda x: (x.parent.name.casefold(), x.name.casefold()))
    return found


def _squash(text: Any) -> str:
    return "".join(ch for ch in str(text or "").casefold() if ch.isalnum())


def load_cost_centers(reference_dir: Path | str) -> list[tuple[str, str]]:
    """读取 Cost-Centers.xlsx（如有）。返回 [(code, name), ...]。"""
    ref = Path(reference_dir) if reference_dir else None
    if not ref or not ref.is_dir():
        return []
    target = None
    for candidate in ("Cost-Centers.xlsx", "Cost_Centers.xlsx", "CostCenters.xlsx"):
        p = ref / candidate
        if p.is_file():
            target = p
            break
    if target is None:
        return []
    try:
        import openpyxl

        wb = openpyxl.load_workbook(target, read_only=True, data_only=True)
        ws = wb.active
        rows = list(ws.iter_rows(values_only=True))
        wb.close()
    except Exception:
        return []
    if not rows:
        return []
    headers = [str(h or "").strip().lower() for h in rows[0]]
    code_idx = next((i for i, h in enumerate(headers) if "code" in h), 0)
    name_idx = next((i for i, h in enumerate(headers) if "cost center" in h and "code" not in h), 1)
    result: list[tuple[str, str]] = []
    for row in rows[1:]:
        code = str(row[code_idx] or "").strip() if code_idx < len(row) else ""
        name = str(row[name_idx] or "").strip() if name_idx < len(row) else ""
        if code or name:
            result.append((code, name))
    return result


def match_cost_center(folder_name: str, cost_centers: list[tuple[str, str]]) -> tuple[str, str]:
    """按文件夹名称匹配成本中心；无表或文件夹不像时返回 skip_reason 跳过。"""
    if not cost_centers:
        return "", "未提供 Cost-Centers 表格文件，跳过成本中心核对"
    key = _squash(folder_name)
    if not key or len(key) < 3:
        return "", f"文件夹名「{folder_name}」不像成本中心，跳过核对"

    for code, name in cost_centers:
        if key == _squash(code) or key == _squash(name):
            return name or code, ""
    for code, name in cost_centers:
        sn = _squash(name)
        sc = _squash(code)
        if (sn and (key in sn or sn in key)) or (sc and key in sc):
            return name or code, ""
    return "", f"文件夹名「{folder_name}」未匹配到 Cost-Centers 表格项，跳过核对"


def apply_reporting_dates(
    invoice_date_iso: str,
    target_month: str = "",
    reporting_period: str = "monthly",
) -> tuple[str, str, str, str, str]:
    """套用五日期规则：返回 (voucher, invoice, supply, effective, due)。"""
    inv = (invoice_date_iso or "").strip()
    if not inv:
        return "", "", "", "", ""
    if reporting_period == "monthly" and target_month and re.fullmatch(r"\d{4}-\d{2}", target_month):
        if inv[:7] != target_month:
            first_day = f"{target_month}-01"
            return first_day, inv, first_day, inv, inv
    return inv, inv, inv, inv, inv


def normalize_date_iso(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", text)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    for fmt in (
        "%d-%b-%Y", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d",
        "%d.%m.%Y", "%d %b %Y", "%B %d, %Y", "%d-%b-%y",
    ):
        try:
            return datetime.strptime(text, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return text


def fix_day_month_swap(date_iso: str, filename: str) -> str:
    """票面 "11-10-2026" 这类日月歧义被识别反了时，用文件名中的 =MMDD= 纠正。

    只在识别结果的日、月对调后恰好等于文件名日期时才纠正，其他情况原样返回。
    """
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", date_iso or "")
    f = re.search(r"=(\d{2})(\d{2})=", filename or "")
    if not m or not f:
        return date_iso
    year, mon, day = m.groups()
    f_mon, f_day = f.groups()
    if (mon, day) != (f_mon, f_day) and (day, mon) == (f_mon, f_day):
        return f"{year}-{f_mon}-{f_day}"
    return date_iso


def recheck_swapped_dates(expected: InvoiceExpected, cfg: ReleaseConfig) -> bool:
    """已缓存的标准答案若发票日期日月读反，按文件名纠正并重算五日期。返回是否改动。"""
    inv = normalize_date_iso(expected.invoice_date)
    fixed = fix_day_month_swap(inv, expected.filename)
    if not fixed or fixed == inv:
        return False
    v_d, i_d, s_d, e_d, d_d = apply_reporting_dates(fixed, cfg.target_month, cfg.reporting_period)
    expected.voucher_date, expected.invoice_date, expected.supply_date = v_d, i_d, s_d
    expected.effective_date, expected.due_date = e_d, d_d
    return True


def apply_recognition_to_expected(
    expected: InvoiceExpected,
    rec: dict[str, Any],
    cfg: ReleaseConfig,
) -> InvoiceExpected:
    """将缓存或 AI 识别出的票面 JSON 填充进 InvoiceExpected。"""
    expected.recognized = True
    if rec.get("invoice_no"):
        expected.invoice_no = str(rec["invoice_no"]).strip()
    inv_date = fix_day_month_swap(normalize_date_iso(rec.get("invoice_date")), expected.filename)
    if inv_date:
        v_d, i_d, s_d, e_d, d_d = apply_reporting_dates(inv_date, cfg.target_month, cfg.reporting_period)
        expected.voucher_date = normalize_date_iso(rec.get("voucher_date")) or v_d
        expected.invoice_date = i_d
        expected.supply_date = normalize_date_iso(rec.get("supply_date")) or s_d
        expected.effective_date = normalize_date_iso(rec.get("effective_date")) or e_d
        expected.due_date = normalize_date_iso(rec.get("due_date")) or d_d
    if rec.get("purchase_account") and not expected.purchase_account:
        expected.purchase_account = str(rec["purchase_account"]).strip()
    if rec.get("cost_center") and not expected.cost_center and not expected.cost_center_skip_reason:
        expected.cost_center = str(rec["cost_center"]).strip()
    return expected


OVERRIDES_FILE = "expected-overrides.json"
_OVERRIDE_DATE_KEYS = ("voucher_date", "supply_date", "effective_date", "due_date")


def load_expected_overrides(data_dir: Path | str | None = None) -> dict[str, dict]:
    """读取人工核定值 data/expected-overrides.json：{凭证号: {invoice_no, invoice_date, ...}}。

    用途：AI 读原发票读错时，人工对照原发票 / 文件名 / ERP 核定正确值，覆盖标准答案。
    2026-12-02 实测：69 张待发布票里约 12 张是 AI 把发票号或日期读错，ERP 本身是对的。
    """
    import json

    from .paths import DEFAULT_CONFIG_DIR

    path = Path(data_dir or DEFAULT_CONFIG_DIR) / OVERRIDES_FILE
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    items = raw.get("vouchers", raw) if isinstance(raw, dict) else {}
    return {str(k).upper(): v for k, v in items.items() if isinstance(v, dict)}


def apply_expected_overrides(
    expected: InvoiceExpected,
    cfg: ReleaseConfig,
    overrides: dict[str, dict] | None = None,
) -> list[str]:
    """按凭证号套用人工核定值；改了发票日期就按五日期规则重算。返回改动说明（无改动为空列表）。"""
    ov = (overrides if overrides is not None else load_expected_overrides()).get((expected.voucher_no or "").upper())
    if not ov:
        return []
    changes: list[str] = []
    if ov.get("invoice_no") and ov["invoice_no"] != expected.invoice_no:
        changes.append(f"发票号 {expected.invoice_no or '-'} → {ov['invoice_no']}")
        expected.invoice_no = str(ov["invoice_no"]).strip()
    inv_date = normalize_date_iso(ov.get("invoice_date"))
    if inv_date:
        v_d, i_d, s_d, e_d, d_d = apply_reporting_dates(inv_date, cfg.target_month, cfg.reporting_period)
        if i_d != expected.invoice_date:
            changes.append(f"发票日期 {expected.invoice_date or '-'} → {i_d}")
        expected.voucher_date, expected.invoice_date, expected.supply_date = v_d, i_d, s_d
        expected.effective_date, expected.due_date = e_d, d_d
    for key in _OVERRIDE_DATE_KEYS:
        val = normalize_date_iso(ov.get(key))
        if val:
            setattr(expected, key, val)
    if changes:
        expected.recognized = True
    return changes


def build_expected_for_pdf(
    pdf_path: Path,
    cfg: ReleaseConfig,
    bridge: QuickDiceBridge,
    entry_cache: dict[str, dict] | None = None,
    cost_centers: list[tuple[str, str]] | None = None,
    check_orientation: bool = False,
) -> InvoiceExpected:
    """为单张原发票构建 9 项标准答案（优先复用已有识别缓存）。"""
    parsed = parse_invoice_filename(pdf_path.stem, cfg.voucher_prefix)
    sha = sha256_file(pdf_path)

    orient_dir = "auto"
    orient_rot = 0
    if check_orientation:
        orient = ensure_upright_pdf(pdf_path, cfg.resolved_output_dir() / "_upright")
        orient_dir = orient.reading_direction
        orient_rot = orient.rotation_needed

    cc_list = cost_centers if cost_centers is not None else load_cost_centers(cfg.reference_dir)
    if cfg.check_cost_center:
        cc_name, cc_skip = match_cost_center(pdf_path.parent.name, cc_list)
    else:
        cc_name, cc_skip = "", "用户已关闭成本中心核对"

    expected = InvoiceExpected(
        pdf_path=str(pdf_path),
        pdf_sha256=sha,
        folder_name=pdf_path.parent.name,
        filename=pdf_path.name,
        voucher_no=parsed.voucher_no,
        voucher_source=parsed.voucher_source,
        invoice_no=parsed.invoice_no,
        cost_center=cc_name,
        cost_center_skip_reason=cc_skip,
        reading_direction=orient_dir,
        rotation_applied=orient_rot,
    )

    cache = entry_cache if entry_cache is not None else bridge.load_entry_data()
    matched_entry = _find_in_entry_cache(cache, pdf_path, sha, parsed.invoice_no)
    if matched_entry:
        apply_recognition_to_expected(expected, matched_entry, cfg)
    else:
        # 其次复用 inspect 的 pdf-cache（0 费用秒过）
        shared_rec = bridge.find_shared_pdf_cache(sha)
        if shared_rec:
            apply_recognition_to_expected(expected, shared_rec, cfg)

    apply_expected_overrides(expected, cfg)  # 人工核定值最后覆盖
    return expected


def _find_in_entry_cache(
    cache: dict[str, dict],
    pdf_path: Path,
    sha: str,
    invoice_no: str,
) -> dict | None:
    if not cache:
        return None
    norm_target = _squash(invoice_no)
    for key, val in cache.items():
        if not isinstance(val, dict):
            continue
        if sha and val.get("source_sha") == sha:
            return val
        src_pdf = str(val.get("source_pdf") or "")
        if src_pdf and Path(src_pdf).name.casefold() == pdf_path.name.casefold():
            return val
        if norm_target and (_squash(key) == norm_target or _squash(val.get("invoice_no")) == norm_target):
            return val
    return None

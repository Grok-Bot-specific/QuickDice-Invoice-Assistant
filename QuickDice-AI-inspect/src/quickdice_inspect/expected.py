"""原发票扫描与「标准答案（InvoiceExpected）」生成。

直接复用 录票项目 QuickDice-AI-Project 的识别结果、参考表与日期/供应商规则：
- 供应商详情：一切以发票票面为准，有则填，没有则跳过留空（楼号 4 位 / 附加号 4 位 / 邮编 5 位）。
- Cost Center：与原发票文件夹名和 Cost-Centers 表格核对；无表或文件夹不像时自动标记跳过。
- 翻转与阅读方向：自动检测翻转并转正，兼容从左到右与从右到左（阿语）发票。
"""
from __future__ import annotations

from datetime import date
import hashlib
import json
from pathlib import Path
import re
from typing import Any

from .bridge import QuickDiceBridge
from .config import InspectConfig
from .models import InvoiceExpected, LineItemData, SupplierDetailsData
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
    """递归扫描原发票 PDF，按 (父文件夹名, 文件名) 升序排列（沿用 R-73）。"""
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


def _digits_exact(value: Any, length: int) -> str:
    """严格位数数字过滤（R-39）：位数不对一律留空，不补零不截断。"""
    digits = re.sub(r"\D+", "", str(value or ""))
    return digits if len(digits) == length else ""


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
    """按文件夹名称匹配成本中心。

    返回 (matched_name, skip_reason)。
    规则（用户确认）：无表格或文件夹名称不像成本中心时，返回 skip_reason 跳过核对。
    """
    if not cost_centers:
        return "", "未提供 Cost-Centers 表格文件，跳过成本中心核对"
    key = _squash(folder_name)
    if not key or len(key) < 3:
        return "", f"文件夹名「{folder_name}」不像成本中心，跳过核对"

    # 精确匹配或包含匹配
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
    """套用五日期规则（沿用 R-10 / R-52）：返回 (voucher, invoice, supply, effective, due)。"""
    inv = (invoice_date_iso or "").strip()
    if not inv:
        return "", "", "", "", ""
    if reporting_period == "monthly" and target_month and re.fullmatch(r"\d{4}-\d{2}", target_month):
        if inv[:7] != target_month:
            first_day = f"{target_month}-01"
            return first_day, inv, first_day, inv, inv
    return inv, inv, inv, inv, inv


def _normalize_date_iso(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", text)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    from datetime import datetime

    for fmt in (
        "%d-%b-%Y", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d",
        "%d.%m.%Y", "%d %b %Y", "%B %d, %Y", "%d-%b-%y",
    ):
        try:
            return datetime.strptime(text, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return text


def _build_supplier_details(raw: dict[str, Any]) -> SupplierDetailsData:
    """一切与发票对应：有则填，没有则跳过留空（严格位数过滤 R-39）。"""
    return SupplierDetailsData(
        supplier_name_en=str(raw.get("supplier_name_en") or raw.get("name_en") or "").strip(),
        supplier_name_ar=str(raw.get("supplier_name_ar") or raw.get("name_ar") or "").strip(),
        supplier_vat=re.sub(r"\D+", "", str(raw.get("supplier_vat") or raw.get("vat") or "")),
        other_id_type=str(raw.get("other_id_type") or "").strip(),
        supplier_other_id=str(raw.get("supplier_other_id") or raw.get("cr_number") or "").strip(),
        street_en=str(raw.get("street_en") or raw.get("street") or "").strip(),
        street_ar=str(raw.get("street_ar") or "").strip(),
        additional_address_en=str(raw.get("additional_address_en") or raw.get("additional_address") or "").strip(),
        additional_address_ar=str(raw.get("additional_address_ar") or "").strip(),
        building_number=_digits_exact(raw.get("building_number"), 4),
        city_en=str(raw.get("city_en") or raw.get("city") or "").strip(),
        city_ar=str(raw.get("city_ar") or "").strip(),
        additional_number=_digits_exact(raw.get("additional_number"), 4),
        province_en=str(raw.get("province_en") or raw.get("province") or "").strip(),
        province_ar=str(raw.get("province_ar") or "").strip(),
        postal_code=_digits_exact(raw.get("postal_code"), 5),
        district_en=str(raw.get("district_en") or raw.get("district") or "").strip(),
        district_ar=str(raw.get("district_ar") or "").strip(),
        country_code=str(raw.get("country_code") or "Saudi Arabia").strip(),
    )


def build_expected_for_pdf(
    pdf_path: Path,
    cfg: InspectConfig,
    bridge: QuickDiceBridge,
    entry_cache: dict[str, dict] | None = None,
    cost_centers: list[tuple[str, str]] | None = None,
) -> InvoiceExpected:
    """为单张原发票构建标准答案（优先复用 QuickDice-AI-Project 已有识别/录入数据）。"""
    parsed = parse_invoice_filename(pdf_path.stem, cfg.voucher_prefix)
    sha = sha256_file(pdf_path)

    # 检测翻转与阅读方向（不改原文件，临时转正副本放输出目录 _upright）
    orient = ensure_upright_pdf(pdf_path, cfg.resolved_output_dir() / "_upright")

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
        reading_direction=orient.reading_direction,
        rotation_applied=orient.rotation_needed,
    )

    # 尝试从 QuickDice-AI-Project 的 ERP-ENTRY-DATA.json 匹配已识别数据
    cache = entry_cache if entry_cache is not None else bridge.load_entry_data()
    matched_entry = _find_in_entry_cache(cache, pdf_path, sha, parsed.invoice_no)
    if matched_entry:
        _populate_from_entry(expected, matched_entry, cfg)

    apply_expected_overrides(expected, cfg)  # 人工核定值最后覆盖
    return expected


OVERRIDES_FILE = "expected-overrides.json"
_OVERRIDE_DATE_KEYS = ("voucher_date", "supply_date", "effective_date", "due_date")


def load_expected_overrides(data_dir: Path | str | None = None) -> dict[str, dict]:
    """读取人工核定值 data/expected-overrides.json：{凭证号: {invoice_no, invoice_date, ...}}。

    与发布程序同一格式。AI 读原发票读错时，人工对照原发票 / 文件名 / ERP 核定正确值，覆盖标准答案，
    避免「自动纠错」把 ERP 里本来对的值改成 AI 读错的值（2026-12-02 实测约 12 张是 AI 读错）。
    """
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
    cfg: InspectConfig,
    overrides: dict[str, dict] | None = None,
) -> list[str]:
    """按凭证号套用人工核定值；改了发票日期就按五日期规则重算。返回改动说明。"""
    ov = (overrides if overrides is not None else load_expected_overrides()).get((expected.voucher_no or "").upper())
    if not ov:
        return []
    changes: list[str] = []
    if ov.get("invoice_no") and ov["invoice_no"] != expected.invoice_no:
        changes.append(f"发票号 {expected.invoice_no or '-'} → {ov['invoice_no']}")
        expected.invoice_no = str(ov["invoice_no"]).strip()
    inv_date = _normalize_date_iso(ov.get("invoice_date"))
    if inv_date:
        v_d, i_d, s_d, e_d, d_d = apply_reporting_dates(inv_date, cfg.target_month, cfg.reporting_period)
        if i_d != expected.invoice_date:
            changes.append(f"发票日期 {expected.invoice_date or '-'} → {i_d}")
        expected.voucher_date, expected.invoice_date, expected.supply_date = v_d, i_d, s_d
        expected.effective_date, expected.due_date = e_d, d_d
    for key in _OVERRIDE_DATE_KEYS:
        val = _normalize_date_iso(ov.get(key))
        if val:
            setattr(expected, key, val)
    changes.extend(_apply_face_overrides(expected, ov))
    if changes:
        expected.recognized = True
    return changes


def _money(value: Any) -> float:
    try:
        return float(str(value).replace(",", "").strip() or 0)
    except ValueError:
        return 0.0


def _apply_face_overrides(expected: InvoiceExpected, ov: dict) -> list[str]:
    """人工核定的供应商 / 明细 / 金额（2026-12-08）。

    AI 读原发票会整张读错：020534 把买方 VAT 当卖方、金额读成 60132；020571 读成别家供应商；
    020574 读错数量后又加了折扣。只核定发票号和日期挡不住，「自动纠错」照样按读错的明细重传。
    lines 每行写 item_code / description / unit / qty / unit_price / discount / stock_group，
    金额按 15% VAT 算出来，跟 ERP 一样保留到分。
    """
    changes: list[str] = []
    for key, label in (("supplier_code", "供应商代码"), ("supplier_vat", "供应商 VAT")):
        val = str(ov.get(key) or "").strip()
        if val:
            changes.append(f"{label} {getattr(expected, key) or '-'} → {val}")
            setattr(expected, key, val)
            if key == "supplier_code":
                expected.supplier_overridden = True
            if key == "supplier_vat":
                expected.supplier_details.supplier_vat = val
    raw_lines = ov.get("lines")
    if isinstance(raw_lines, list) and raw_lines:
        lines: list[LineItemData] = []
        for idx, ln in enumerate(raw_lines, start=1):
            qty, price, disc = _money(ln.get("qty")), _money(ln.get("unit_price")), _money(ln.get("discount"))
            amount = round(qty * price - disc, 2)
            vat = round(amount * 0.15, 2)
            lines.append(LineItemData(
                row_no=idx,
                item_code=str(ln.get("item_code") or "").strip(),
                description=str(ln.get("description") or "").strip(),
                unit=str(ln.get("unit") or "").strip(),
                qty=str(ln.get("qty") or ""),
                unit_price=str(ln.get("unit_price") or ""),
                discount=str(ln.get("discount") or "0"),
                amount=f"{amount:.2f}",
                vat_desc="15%",
                vat=f"{vat:.2f}",
                total=f"{amount + vat:.2f}",
                stock_group=str(ln.get("stock_group") or "Material").strip(),
            ))
        expected.lines = lines
        expected.lines_overridden = True
        changes.append(f"明细按人工核定 {len(lines)} 行")
    for key, label in (("amount_total", "税前"), ("vat_total", "VAT"), ("grand_total", "Total")):
        if ov.get(key) not in (None, ""):
            val = f"{_money(ov[key]):.2f}"
            changes.append(f"{label} {getattr(expected, key) or '-'} → {val}")
            setattr(expected, key, val)
    return changes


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


def _populate_from_entry(expected: InvoiceExpected, entry: dict[str, Any], cfg: InspectConfig) -> None:
    expected.recognized = True
    if entry.get("invoice_no"):
        expected.invoice_no = str(entry["invoice_no"]).strip()
    inv_date = _normalize_date_iso(entry.get("invoice_date"))
    v_d, i_d, s_d, e_d, d_d = apply_reporting_dates(inv_date, cfg.target_month, cfg.reporting_period)
    expected.voucher_date = _normalize_date_iso(entry.get("voucher_date")) or v_d
    expected.invoice_date = i_d
    expected.supply_date = _normalize_date_iso(entry.get("supply_date")) or s_d
    expected.effective_date = _normalize_date_iso(entry.get("effective_date")) or e_d
    expected.due_date = _normalize_date_iso(entry.get("due_date")) or d_d

    expected.supplier_code = str(entry.get("supplier_code") or entry.get("supplier_account") or "").strip()
    expected.supplier_name = str(entry.get("supplier_name") or "").strip()
    expected.supplier_vat = re.sub(r"\D+", "", str(entry.get("supplier_vat") or ""))
    if isinstance(entry.get("supplier_details"), dict):
        expected.supplier_details = _build_supplier_details(entry["supplier_details"])
        if not expected.supplier_details.supplier_vat and expected.supplier_vat:
            expected.supplier_details.supplier_vat = expected.supplier_vat

    expected.purchase_account = str(entry.get("purchase_account") or "").strip()
    if entry.get("cost_center") and not expected.cost_center and not expected.cost_center_skip_reason:
        expected.cost_center = str(entry["cost_center"]).strip()

    expected.amount_total = str(entry.get("subtotal") or entry.get("net_total") or "").strip()
    expected.vat_total = str(entry.get("vat_total") or entry.get("vat_amount") or "").strip()
    expected.grand_total = str(entry.get("grand_total") or entry.get("total_amount") or "").strip()

    raw_lines = entry.get("lines") or []
    lines: list[LineItemData] = []
    for idx, ln in enumerate(raw_lines, start=1):
        if not isinstance(ln, dict):
            continue
        lines.append(
            LineItemData(
                row_no=idx,
                item_code=str(ln.get("code") or ln.get("item_code") or "").strip(),
                description=str(ln.get("description") or "").strip(),
                unit=str(ln.get("unit") or ln.get("uom") or "").strip(),
                qty=str(ln.get("quantity") or ln.get("qty") or "").strip(),
                unit_price=str(ln.get("unit_price") or "").strip(),
                discount=str(ln.get("discount") or "0").strip(),
                amount=str(ln.get("amount") or ln.get("line_amount") or "").strip(),
                vat_desc=str(ln.get("vat_desc") or "").strip(),
                vat=str(ln.get("vat") or "").strip(),
                total=str(ln.get("total") or "").strip(),
                stock_group=str(ln.get("stock_group") or "").strip(),
            )
        )
    expected.lines = lines

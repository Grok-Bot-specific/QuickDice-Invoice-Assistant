"""13 项核对引擎与 Unit Price / Discount 金额微调算法。

严格按用户确认规则实现：
- 不强制核对票面税前合计；Amount 合计容差宽松（要求不高，别差太大就行）。
- VAT 合计与 Total 含税总金额对准票面；容差可在 Unit Price 与 Discount 中微调对准。
- 供应商详情页：票面有则核对/补填，没有则跳过留空；老供应商沿用 QuickDice-AI-Project 规矩（只补空不覆盖，除非 VAT 不同）。
- Cost Center：无表或文件夹不像时直接跳过。
- Document Viewer（PDF 附件）：只核对发票号。
- 已审核/已过账锁定的票：只核对并记录，不修改。
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from difflib import SequenceMatcher
import re
from typing import Any

from .config import InspectConfig
from .models import (
    CheckItem,
    CheckStatus,
    ErpSnapshot,
    InvoiceExpected,
    LineItemData,
    SupplierDetailsData,
)

SUPPLIER_DETAIL_FIELDS: list[tuple[str, str]] = [
    ("supplier_name_en", "供应商英文名"),
    ("supplier_name_ar", "供应商阿语名"),
    ("supplier_vat", "供应商 VAT"),
    ("other_id_type", "Other ID Type"),
    ("supplier_other_id", "Supplier Other ID (CR)"),
    ("street_en", "街道(英)"),
    ("street_ar", "街道(阿)"),
    ("additional_address_en", "附加地址(英)"),
    ("additional_address_ar", "附加地址(阿)"),
    ("building_number", "楼号(4位)"),
    ("city_en", "城市(英)"),
    ("city_ar", "城市(阿)"),
    ("additional_number", "附加号(4位)"),
    ("province_en", "省/州(英)"),
    ("province_ar", "省/州(阿)"),
    ("postal_code", "邮编(5位)"),
    ("district_en", "区/街区(英)"),
    ("district_ar", "区/街区(阿)"),
    ("country_code", "国家代码"),
]


def _dec(value: Any) -> Decimal | None:
    if value is None:
        return None
    text = re.sub(r"[^\d.\-+]", "", str(value).replace(",", ""))
    if not text or text in (".", "-", "+"):
        return None
    try:
        return Decimal(text)
    except Exception:
        return None


def _fmt_dec(val: Decimal, places: int = 6) -> str:
    q = val.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    text = f"{q:.{places}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def _norm_alnum(text: Any) -> str:
    return re.sub(r"[^0-9A-Za-z]+", "", str(text or "")).upper()


def _parse_date(raw: Any) -> str:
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


def _same_date(a: str, b: str) -> bool:
    pa, pb = _parse_date(a), _parse_date(b)
    return bool(pa and pb and pa == pb)


def _first_line_sim(a: str, b: str) -> float:
    la = (a or "").splitlines()[0].strip().lower() if a else ""
    lb = (b or "").splitlines()[0].strip().lower() if b else ""
    if not la or not lb:
        return 0.0
    # 沿用 erp_entry.py 经验：ERP 列宽会截断长描述，超过 40 字符时只比前缀
    if len(la) > 40 or len(lb) > 40:
        la, lb = la[:40], lb[:40]
    return SequenceMatcher(None, la, lb).ratio()


def _code_key(code) -> str:
    """编码只比字母数字：录票/重传时加的微扰点号、空格（06.599 / RN.TL-00028）不算不同。"""
    return re.sub(r"[^0-9A-Z]", "", str(code or "").upper())


def _num_close(a, b, tol: str = "0.01") -> bool:
    da, db = _dec(a), _dec(b)
    return da is not None and db is not None and abs(da - db) <= Decimal(tol)


def master_renamed(want, got) -> bool:
    """ERP 用物料主档名称替换了描述，但这一行本身没传错：编码（忽略符号）、数量、单价都一致。

    want / got 可以是 LineItemData，也可以是录票 erp_entry 的 dict（code / quantity / unit_price）。
    ITEM- 开头的编码是旧版撞号的老问题，那种是真换成了别的商品，不算。
    """
    def pick(obj, *names):
        for n in names:
            v = obj.get(n) if isinstance(obj, dict) else getattr(obj, n, None)
            if v not in (None, ""):
                return v
        return None

    w_code, g_code = _code_key(pick(want, "item_code", "code")), _code_key(pick(got, "item_code", "code"))
    if not w_code or w_code != g_code or g_code.startswith("ITEM"):
        return False
    return (_num_close(pick(want, "qty", "quantity"), pick(got, "qty", "quantity"))
            and _num_close(pick(want, "unit_price"), pick(got, "unit_price")))


def line_facts(want, got) -> str:
    """一行明细的票面/ERP 原文对照，写进日志和报告：编码、描述（首行前 40 字）、数量、单价。"""
    def pick(obj, *names):
        for n in names:
            v = obj.get(n) if isinstance(obj, dict) else getattr(obj, n, None)
            if v not in (None, ""):
                return str(v)
        return ""

    def one(obj):
        desc = (pick(obj, "description").splitlines() or [""])[0].strip()[:40]
        return (f"{pick(obj, 'item_code', 'code') or '-'}「{desc}」"
                f" 数量{pick(obj, 'qty', 'quantity') or '-'} 单价{pick(obj, 'unit_price') or '-'}")

    return f"票面 {one(want)} → ERP {one(got)}"


def compute_supplier_detail_patches(
    expected: SupplierDetailsData,
    actual: SupplierDetailsData,
) -> tuple[dict[str, str], bool]:
    """按 QuickDice-AI-Project 规矩计算供应商详情需要补填/修改的字段。

    规则：
    - 票面没有值的字段一律跳过，不覆盖也不编造。
    - VAT 相同（或票面无 VAT）：只补 ERP 里的空字段，不覆盖已有值。
    - VAT 不同：用新票有值的字段替换老档案（含 VAT）。
    返回 (patches_dict, vat_differs)。
    """
    exp_vat = re.sub(r"\D+", "", expected.supplier_vat or "")
    act_vat = re.sub(r"\D+", "", actual.supplier_vat or "")
    vat_differs = bool(exp_vat and act_vat and exp_vat != act_vat)

    patches: dict[str, str] = {}
    for field_name, _label in SUPPLIER_DETAIL_FIELDS:
        exp_val = str(getattr(expected, field_name, "") or "").strip()
        act_val = str(getattr(actual, field_name, "") or "").strip()
        if not exp_val:
            # 票面没有 → 跳过留空
            continue
        if vat_differs:
            if exp_val.casefold() != act_val.casefold():
                patches[field_name] = exp_val
        else:
            if not act_val:
                patches[field_name] = exp_val
    return patches, vat_differs


def tune_lines_for_vat_and_total(
    lines: list[LineItemData],
    target_vat: Any,
    target_total: Any,
    vat_rate: Decimal = Decimal("0.15"),
) -> tuple[list[LineItemData], str]:
    """在 Unit Price 与 Discount 中微调，使 VAT 与 Total 列精确对准票面。

    思路：
    1. 已知票面目标含税总额 target_total（及可选 target_vat），目标税前 = target_total - target_vat
       （若未给 target_vat 则按 target_total / (1 + vat_rate) 反推）。
    2. 如果当前明细 `sum(qty * unit_price - discount)` 略高于目标税前，优先通过最后一行（或最大金额行）
       微调 `Discount` 吸收正向差额（最多两位小数或六位小数）；
    3. 如果当前明细略低于目标税前（无法用正折扣调高），则按比例微调 `Unit Price`（最多 6 位小数，
       最后一行吸收残差），使行税前合计精确等于目标税前，从而使 VAT 与 Total 对准票面。
    """
    if not lines:
        return lines, ""
    t_total = _dec(target_total)
    t_vat = _dec(target_vat)
    if t_total is None or t_total <= 0:
        return lines, ""

    if t_vat is not None and t_vat >= 0:
        target_net = t_total - t_vat
    else:
        target_net = (t_total / (Decimal("1") + vat_rate)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        t_vat = t_total - target_net

    if target_net <= 0:
        return lines, ""

    parsed: list[tuple[Decimal, Decimal, Decimal]] = []
    for ln in lines:
        q = _dec(ln.qty)
        p = _dec(ln.unit_price)
        d = _dec(ln.discount) or Decimal("0")
        if q is None or p is None or q <= 0:
            return lines, ""
        parsed.append((q, p, d))

    current_net = sum((q * p - d for q, p, d in parsed), Decimal("0"))
    diff = current_net - target_net
    if abs(diff) <= Decimal("0.005"):
        return lines, ""

    tuned = [
        LineItemData(
            row_no=ln.row_no,
            item_code=ln.item_code,
            description=ln.description,
            unit=ln.unit,
            qty=ln.qty,
            unit_price=ln.unit_price,
            discount=ln.discount,
            amount=ln.amount,
            vat_desc=ln.vat_desc,
            vat=ln.vat,
            total=ln.total,
            stock_group=ln.stock_group,
        )
        for ln in lines
    ]

    # 情况 1：当前税前略高于目标，且最后一行净额足够容纳该微调折扣 → 优先调 Discount
    last_q, last_p, last_d = parsed[-1]
    last_gross = last_q * last_p
    new_last_d = last_d + diff
    if diff > 0 and Decimal("0") <= new_last_d < last_gross:
        tuned[-1].discount = _fmt_dec(new_last_d, 6)
        new_net = last_gross - new_last_d
        tuned[-1].amount = _fmt_dec(new_net, 2)
        return tuned, f"微调第 {len(tuned)} 行 Discount ({last_d} → {tuned[-1].discount})，使 VAT({t_vat}) 与 Total({t_total}) 对准票面"

    # 情况 2：按比例微调 Unit Price（保留现有 Discount，最后一行吸收残差）
    gross_sum = sum((q * p for q, p, _ in parsed), Decimal("0"))
    total_disc = sum((d for _, _, d in parsed), Decimal("0"))
    target_gross = target_net + total_disc
    if gross_sum <= 0 or target_gross <= 0:
        return lines, ""

    ratio = target_gross / gross_sum
    acc_gross = Decimal("0")
    for idx, (q, p, d) in enumerate(parsed):
        if idx == len(parsed) - 1:
            rem = target_gross - acc_gross
            new_p = rem / q
        else:
            new_p = (p * ratio).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
            acc_gross += q * new_p
        tuned[idx].unit_price = _fmt_dec(new_p, 6)
        tuned[idx].amount = _fmt_dec(q * new_p - d, 2)

    return tuned, f"微调各行 Unit Price（税前 {current_net} → {target_net}），使 VAT({t_vat}) 与 Total({t_total}) 对准票面"


def compare_invoice(
    expected: InvoiceExpected,
    actual: ErpSnapshot,
    cfg: InspectConfig,
) -> list[CheckItem]:
    """执行全部 13 项核对，返回逐项 CheckItem 列表。"""
    locked = actual.is_locked

    def _status_for_diff(default_status: CheckStatus = CheckStatus.MISMATCH) -> CheckStatus:
        return CheckStatus.LOCKED if locked else default_status

    checks: list[CheckItem] = []

    # 1. Supplier Invoice No（发票号）
    exp_inv, act_inv = expected.invoice_no.strip(), actual.invoice_no.strip()
    if not exp_inv:
        checks.append(CheckItem("invoice_no", "Supplier Invoice No（发票号）", "", act_inv, CheckStatus.SKIPPED, "原发票未提供发票号"))
    elif _norm_alnum(exp_inv) == _norm_alnum(act_inv):
        checks.append(CheckItem("invoice_no", "Supplier Invoice No（发票号）", exp_inv, act_inv, CheckStatus.MATCH))
    else:
        checks.append(CheckItem("invoice_no", "Supplier Invoice No（发票号）", exp_inv, act_inv, _status_for_diff(), "发票号与票面不一致", fixable=not locked))

    # 2~4. Voucher Date / Invoice Date / Supply Date
    for key, label, exp_d, act_d in (
        ("voucher_date", "Voucher Date（凭证日期）", expected.voucher_date, actual.voucher_date),
        ("invoice_date", "Invoice Date（发票日期）", expected.invoice_date, actual.invoice_date),
        ("supply_date", "Supply Date（供货日期）", expected.supply_date, actual.supply_date),
    ):
        if not exp_d:
            checks.append(CheckItem(key, label, "", act_d, CheckStatus.SKIPPED, "原发票未识别出日期"))
        elif _same_date(exp_d, act_d):
            checks.append(CheckItem(key, label, _parse_date(exp_d), act_d, CheckStatus.MATCH))
        else:
            checks.append(CheckItem(key, label, _parse_date(exp_d), act_d, _status_for_diff(), "日期不一致", fixable=not locked))

    # 5. Supplier Code（供应商代码）
    exp_sc, act_sc = expected.supplier_code.strip().upper(), actual.supplier_code.strip().upper()
    exp_vat = re.sub(r"\D+", "", expected.supplier_vat or "")
    act_vat = re.sub(r"\D+", "", actual.supplier_vat or "")
    if not exp_sc and not exp_vat:
        checks.append(CheckItem("supplier_code", "Supplier Code（供应商代码）", "", act_sc, CheckStatus.SKIPPED, "无预期供应商代码与 VAT"))
    elif (exp_sc and exp_sc == act_sc) or (exp_vat and exp_vat == act_vat and act_sc):
        checks.append(CheckItem("supplier_code", "Supplier Code（供应商代码）", exp_sc or exp_vat, f"{act_sc} ({actual.supplier_name})".strip(), CheckStatus.MATCH))
    else:
        checks.append(
            CheckItem(
                "supplier_code",
                "Supplier Code（供应商代码）",
                f"{exp_sc} / VAT:{exp_vat}".strip(" /"),
                f"{act_sc} / VAT:{act_vat}".strip(" /"),
                _status_for_diff(),
                "供应商代码或 VAT 与原发票不符",
                fixable=bool(exp_sc) and not locked,
            )
        )

    # 6. Create / Edit Ledger Account（供应商详情页）
    patches, vat_differs = compute_supplier_detail_patches(expected.supplier_details, actual.supplier_details)
    if not patches:
        checks.append(CheckItem("supplier_details", "Create / Edit Ledger Account（供应商详情页）", "与票面一致", "已齐全", CheckStatus.MATCH))
    else:
        field_labels = dict(SUPPLIER_DETAIL_FIELDS)
        summary = "、".join(f"{field_labels.get(k, k)}→{v}" for k, v in patches.items())
        reason = "VAT 不同需替换老档案" if vat_differs else f"有 {len(patches)} 项空字段可按票面补齐"
        checks.append(
            CheckItem(
                "supplier_details",
                "Create / Edit Ledger Account（供应商详情页）",
                summary,
                f"缺/异 {len(patches)} 项",
                _status_for_diff(CheckStatus.MISSING if not vat_differs else CheckStatus.MISMATCH),
                reason,
                fixable=not locked,
            )
        )

    # 7~8. Effective Date / Due Date
    for key, label, exp_d, act_d in (
        ("effective_date", "Effective Date（生效日期）", expected.effective_date, actual.effective_date),
        ("due_date", "Due Date（到期日期）", expected.due_date, actual.due_date),
    ):
        if not exp_d:
            checks.append(CheckItem(key, label, "", act_d, CheckStatus.SKIPPED, "原发票未识别出日期"))
        elif _same_date(exp_d, act_d):
            checks.append(CheckItem(key, label, _parse_date(exp_d), act_d, CheckStatus.MATCH))
        else:
            checks.append(CheckItem(key, label, _parse_date(exp_d), act_d, _status_for_diff(), "日期不一致", fixable=not locked))

    # 9. Purchase Account（采购帐户）
    exp_pa, act_pa = expected.purchase_account.strip(), actual.purchase_account.strip()
    if not exp_pa:
        checks.append(CheckItem("purchase_account", "Purchase Account（采购帐户）", "", act_pa, CheckStatus.SKIPPED, "未配置预期采购帐户"))
    elif exp_pa.casefold() in act_pa.casefold() or act_pa.casefold() in exp_pa.casefold():
        checks.append(CheckItem("purchase_account", "Purchase Account（采购帐户）", exp_pa, act_pa, CheckStatus.MATCH))
    else:
        checks.append(CheckItem("purchase_account", "Purchase Account（采购帐户）", exp_pa, act_pa, _status_for_diff(), "采购帐户不一致", fixable=not locked))

    # 10. Cost Center Account（成本中心）
    if expected.cost_center_skip_reason or not expected.cost_center:
        checks.append(
            CheckItem(
                "cost_center",
                "Cost Center Account（成本中心）",
                "",
                actual.cost_center,
                CheckStatus.SKIPPED,
                expected.cost_center_skip_reason or "无预期成本中心，跳过核对",
            )
        )
    else:
        exp_cc, act_cc = expected.cost_center.strip(), actual.cost_center.strip()
        if _norm_alnum(exp_cc) in _norm_alnum(act_cc) or _norm_alnum(act_cc) in _norm_alnum(exp_cc):
            checks.append(CheckItem("cost_center", "Cost Center Account（成本中心）", exp_cc, act_cc, CheckStatus.MATCH))
        else:
            checks.append(CheckItem("cost_center", "Cost Center Account（成本中心）", exp_cc, act_cc, _status_for_diff(), "成本中心与文件夹/表格不符", fixable=not locked))

    # 11. 商品明细（行数 + 描述 + 宽松 Amount 检查）
    exp_n, act_n = len(expected.lines), len(actual.lines)
    if exp_n == 0:
        checks.append(CheckItem("line_items", "明细（Line Items）", "", f"ERP {act_n} 行", CheckStatus.SKIPPED, "原发票无明细数据"))
    elif act_n == 0:
        checks.append(CheckItem("line_items", "明细（Line Items）", f"{exp_n} 行", "0 行（空）", _status_for_diff(CheckStatus.MISSING), "ERP 明细为空", fixable=not locked))
    elif exp_n != act_n:
        checks.append(CheckItem("line_items", "明细（Line Items）", f"{exp_n} 行", f"{act_n} 行", _status_for_diff(), f"明细行数不符（票面 {exp_n} vs ERP {act_n}）", fixable=not locked))
    else:
        bad_rows = []
        minor_rows = set()  # 只需提醒、不值得重传的行
        severe_desc = False
        for idx, (el, al) in enumerate(zip(expected.lines, actual.lines), start=1):
            if el.description and al.description:
                sim = _first_line_sim(el.description, al.description)
                # 2026-12-07 用户：日志只有结论没细节，没法判断是谁的问题 → 每条都带上票面与 ERP 的原文
                facts = f"（{line_facts(el, al)}）"
                if (al.item_code or "").upper().startswith("ITEM-") or sim < 0.50:
                    if master_renamed(el, al):
                        # 2026-12-07 实测（020374/020399/020435/020441）：编码在 ERP 物料主档已存在时，
                        # ERP 把描述换成主档名称，数量/单价/金额都对。重传 3 次也躲不开，
                        # 微扰编码还会撞上别的票建过的主档。按用户定的 A 方案：照样保存、标需核对，不重传
                        bad_rows.append(f"第{idx}行描述被 ERP 主档换名，编码/数量/单价一致，需核对{facts}")
                        minor_rows.add(len(bad_rows) - 1)
                    else:
                        bad_rows.append(f"第{idx}行明细被替换/不符{facts}")
                        severe_desc = True
                elif sim < 0.75:
                    bad_rows.append(f"第{idx}行描述差异{facts}")
                    minor_rows.add(len(bad_rows) - 1)
            # 人工核定的明细对照 PDF 确认过，数量、单价也要对上（2026-12-08：020573 票面 54×56.60，
            # ERP 是 1×3056.40，金额相同、描述相同，原来判「一致」不重传）。AI 读的明细不严比：数量常读错
            # 单价按 ERP 实际精度 4 位比（票 70：19.9480 vs 19.9487 就差出 0.18 税前），容差 0.00005
            if getattr(expected, "lines_overridden", False) and not (
                _num_close(el.qty, al.qty) and _num_close(el.unit_price, al.unit_price, "0.00005")
            ):
                bad_rows.append(f"第{idx}行数量/单价与人工核定不符（{line_facts(el, al)}）")
                severe_desc = True
        # 宽松检查 Amount 合计（用户：不用必须 0.01，能对最好，不对也别差太大）
        amount_note = ""
        e_amt, a_amt = _dec(expected.amount_total), _dec(actual.amount_total)
        if e_amt is not None and a_amt is not None:
            gap = abs(e_amt - a_amt)
            if gap > Decimal(str(cfg.amount_loose_tolerance)):
                bad_rows.append(f"Amount 合计差额过大({a_amt} vs {e_amt})")
            elif gap > Decimal("0.01"):
                amount_note = f"Amount 略有尾差({a_amt} vs {e_amt})，在宽松容差内"
        if bad_rows:
            # 仅轻微描述截断差异时只提醒不清空；但若明显被主档替换（相似度<0.5 或 ITEM- 撞号）必须允许自动重传
            only_minor_desc = (not severe_desc) and all(i in minor_rows for i in range(len(bad_rows)))
            checks.append(
                CheckItem(
                    "line_items",
                    "明细（Line Items）",
                    f"{exp_n} 行",
                    f"{act_n} 行",
                    _status_for_diff(),
                    "；".join(bad_rows),
                    fixable=(not locked) and (not only_minor_desc),
                )
            )
        else:
            checks.append(CheckItem("line_items", "明细（Line Items）", f"{exp_n} 行", f"{act_n} 行", CheckStatus.MATCH, amount_note))

    # 12. VAT 与 总金额（含税 Total）
    vat_tol = Decimal(str(cfg.vat_total_tolerance))
    e_vat, a_vat = _dec(expected.vat_total), _dec(actual.vat_total)
    e_tot, a_tot = _dec(expected.grand_total), _dec(actual.grand_total)
    money_issues = []
    read_failed = False
    if e_vat is not None and a_vat is not None and abs(e_vat - a_vat) > vat_tol:
        money_issues.append(f"VAT 不符(ERP {a_vat} vs 票面 {e_vat})")
    elif e_vat is not None and a_vat is None:
        money_issues.append(f"ERP 未读到 VAT(票面 {e_vat})")
        read_failed = True
    if e_tot is not None and a_tot is not None and abs(e_tot - a_tot) > vat_tol:
        money_issues.append(f"Total 不符(ERP {a_tot} vs 票面 {e_tot})")
    elif e_tot is not None and a_tot is None:
        money_issues.append(f"ERP 未读到 Total(票面 {e_tot})")
        read_failed = True

    if e_vat is None and e_tot is None:
        checks.append(CheckItem("vat_and_total", "VAT 与 总金额", "", f"VAT:{actual.vat_total} Total:{actual.grand_total}", CheckStatus.SKIPPED, "原发票未识别 VAT/总金额"))
    elif not money_issues:
        checks.append(
            CheckItem(
                "vat_and_total",
                "VAT 与 总金额",
                f"VAT:{expected.vat_total} / Total:{expected.grand_total}",
                f"VAT:{actual.vat_total} / Total:{actual.grand_total}",
                CheckStatus.MATCH,
            )
        )
    elif read_failed:
        # 读图失败（如 http_429）绝不能当成「金额不对」去清空重传明细！
        checks.append(
            CheckItem(
                "vat_and_total",
                "VAT 与 总金额",
                f"VAT:{expected.vat_total} / Total:{expected.grand_total}",
                f"VAT:{actual.vat_total or '未读到'} / Total:{actual.grand_total or '未读到'}",
                CheckStatus.NEEDS_MANUAL,
                "；".join(money_issues) + "（读取失败，不触发重传明细）",
                fixable=False,
            )
        )
    else:
        checks.append(
            CheckItem(
                "vat_and_total",
                "VAT 与 总金额",
                f"VAT:{expected.vat_total} / Total:{expected.grand_total}",
                f"VAT:{actual.vat_total} / Total:{actual.grand_total}",
                _status_for_diff(),
                "；".join(money_issues) + "（可通过微调 Unit Price / Discount 对准）",
                fixable=not locked,
            )
        )

    # 13. Document Viewer（PDF 附件）—— 用户规定：只需要核对发票号就行
    if actual.attachment_present is None:
        # 读附件时出错（如 AI 配额用完）：状态未知，不判缺失、不补传，免得给已有附件的凭证重复上传
        checks.append(
            CheckItem("attachment", "Document Viewer（PDF 附件）", exp_inv or "有附件", "未读出",
                      CheckStatus.SKIPPED, "附件没读出来（识别出错），本次未判定、未补传，请复核")
        )
    elif not actual.attachment_present:
        checks.append(
            CheckItem(
                "attachment",
                "Document Viewer（PDF 附件）",
                exp_inv or "有附件",
                "无附件",
                _status_for_diff(CheckStatus.MISSING),
                "凭证缺少 PDF 附件",
                fixable=not locked,
            )
        )
    elif not exp_inv:
        checks.append(CheckItem("attachment", "Document Viewer（PDF 附件）", "", actual.attachment_invoice_no or "有附件", CheckStatus.MATCH, "已附 PDF（原票号为空仅核存在）"))
    elif _norm_alnum(exp_inv) == _norm_alnum(actual.attachment_invoice_no):
        checks.append(CheckItem("attachment", "Document Viewer（PDF 附件）", exp_inv, actual.attachment_invoice_no, CheckStatus.MATCH, "附件发票号一致"))
    else:
        checks.append(
            CheckItem(
                "attachment",
                "Document Viewer（PDF 附件）",
                exp_inv,
                actual.attachment_invoice_no or "未识别到发票号",
                _status_for_diff(),
                "附件 PDF 的发票号与原发票不一致",
                fixable=not locked,
            )
        )

    return checks

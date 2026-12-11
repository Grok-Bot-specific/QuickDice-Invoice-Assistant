"""发布前 9 项核对引擎。

核对清单（对应用户红框截图 + Document Viewer）：
1. Supplier Invoice No（发票号）
2. Voucher Date（凭证日期）
3. Invoice Date（发票日期）
4. Supply Date（供货日期）
5. Effective Date（生效日期）
6. Due Date（到期日期）
7. Purchase Account（采购帐户：有标准科目按标准比对；未指定标准科目时，ERP 非空放行并记录实际值）
8. Cost Center Account（成本中心：无表或文件夹不像时自动跳过）
9. Document Viewer（PDF 附件：有附件且发票号一致）
"""
from __future__ import annotations

from datetime import datetime
import re
from typing import Any

from .models import CheckItem, CheckStatus, ErpSnapshot, InvoiceExpected


def _norm_alnum(text: Any) -> str:
    return re.sub(r"[^0-9A-Za-z]+", "", str(text or "")).upper()


_GLYPH_MAP = str.maketrans({"I": "1", "L": "1", "O": "0", "S": "5"})
GLYPH_NOTE = "仅差形近字符（I/l/1、O/0、S/5），视为同一发票号"


def _glyph_key(text: Any) -> str:
    """发票号形近字符归一：OCR/识别缓存常把 I 和 1、O 和 0 读混（2026-11-30 实测 TFI1205↔TF11205、
    PMC/SI000115↔PMC/S1000115、S20261007-349↔520261007-349）。其余字符仍须逐字一致。"""
    return _norm_alnum(text).translate(_GLYPH_MAP)


ZERO_NOTE = "纯数字发票号仅差前导 0，视为同一发票号"


def _same_digits_ignoring_zeros(a: Any, b: Any) -> bool:
    """纯数字发票号只差前导 0 视为一致（2026-12-02 实测 0000716 ↔ 附件读成 716）。带字母的不适用。"""
    na, nb = _norm_alnum(a), _norm_alnum(b)
    return bool(na and nb and na.isdigit() and nb.isdigit() and na.lstrip("0") == nb.lstrip("0") and na.lstrip("0"))


def _squash(text: Any) -> str:
    return "".join(ch for ch in str(text or "").casefold() if ch.isalnum())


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


def compare_release_invoice(
    expected: InvoiceExpected,
    actual: ErpSnapshot,
) -> list[CheckItem]:
    """执行发布前全部 9 项核对，返回逐项 CheckItem 列表。"""
    checks: list[CheckItem] = []

    # 1. Supplier Invoice No（发票号）
    exp_inv, act_inv = expected.invoice_no.strip(), actual.invoice_no.strip()
    if not exp_inv:
        checks.append(CheckItem("invoice_no", "1. Supplier Invoice No（发票号）", "", act_inv, CheckStatus.MISSING, "原发票未识别出发票号，无法放行"))
    elif not act_inv:
        checks.append(CheckItem("invoice_no", "1. Supplier Invoice No（发票号）", exp_inv, "", CheckStatus.MISSING, "ERP 发票号为空"))
    elif _norm_alnum(exp_inv) == _norm_alnum(act_inv):
        checks.append(CheckItem("invoice_no", "1. Supplier Invoice No（发票号）", exp_inv, act_inv, CheckStatus.MATCH))
    elif _glyph_key(exp_inv) == _glyph_key(act_inv):
        checks.append(CheckItem("invoice_no", "1. Supplier Invoice No（发票号）", exp_inv, act_inv, CheckStatus.MATCH, GLYPH_NOTE))
    elif _same_digits_ignoring_zeros(exp_inv, act_inv):
        checks.append(CheckItem("invoice_no", "1. Supplier Invoice No（发票号）", exp_inv, act_inv, CheckStatus.MATCH, ZERO_NOTE))
    else:
        checks.append(CheckItem("invoice_no", "1. Supplier Invoice No（发票号）", exp_inv, act_inv, CheckStatus.MISMATCH, "ERP 发票号与原发票不一致"))

    # 2~6. 五个日期
    date_specs = [
        ("voucher_date", "2. Voucher Date（凭证日期）", expected.voucher_date, actual.voucher_date),
        ("invoice_date", "3. Invoice Date（发票日期）", expected.invoice_date, actual.invoice_date),
        ("supply_date", "4. Supply Date（供货日期）", expected.supply_date, actual.supply_date),
        ("effective_date", "5. Effective Date（生效日期）", expected.effective_date, actual.effective_date),
        ("due_date", "6. Due Date（到期日期）", expected.due_date, actual.due_date),
    ]
    for key, label, exp_d, act_d in date_specs:
        exp_clean, act_clean = exp_d.strip(), act_d.strip()
        if not exp_clean:
            checks.append(CheckItem(key, label, "", act_clean, CheckStatus.MISSING, "原发票未识别出日期，无法放行"))
        elif not act_clean:
            checks.append(CheckItem(key, label, exp_clean, "", CheckStatus.MISSING, "ERP 日期为空"))
        elif _same_date(exp_clean, act_clean):
            checks.append(CheckItem(key, label, exp_clean, act_clean, CheckStatus.MATCH))
        else:
            checks.append(
                CheckItem(
                    key,
                    label,
                    exp_clean,
                    act_clean,
                    CheckStatus.MISMATCH,
                    f"期望 {_parse_date(exp_clean)}，ERP 为 {_parse_date(act_clean)}",
                )
            )

    # 7. Purchase Account（采购帐户）
    exp_pa, act_pa = expected.purchase_account.strip(), actual.purchase_account.strip()
    if not exp_pa:
        if act_pa:
            checks.append(
                CheckItem(
                    "purchase_account",
                    "7. Purchase Account（采购帐户）",
                    "(未指定标准科目)",
                    act_pa,
                    CheckStatus.MATCH,
                    f"未指定标准科目，ERP 非空放行（实际：{act_pa}）",
                )
            )
        else:
            checks.append(
                CheckItem(
                    "purchase_account",
                    "7. Purchase Account（采购帐户）",
                    "(应非空)",
                    "",
                    CheckStatus.MISSING,
                    "ERP 采购帐户为空",
                )
            )
    elif not act_pa:
        checks.append(CheckItem("purchase_account", "7. Purchase Account（采购帐户）", exp_pa, "", CheckStatus.MISSING, "ERP 采购帐户为空"))
    elif _squash(exp_pa) == _squash(act_pa) or _squash(exp_pa) in _squash(act_pa) or _squash(act_pa) in _squash(exp_pa):
        checks.append(CheckItem("purchase_account", "7. Purchase Account（采购帐户）", exp_pa, act_pa, CheckStatus.MATCH))
    else:
        checks.append(CheckItem("purchase_account", "7. Purchase Account（采购帐户）", exp_pa, act_pa, CheckStatus.MISMATCH, "采购帐户不一致"))

    # 8. Cost Center Account（成本中心）
    exp_cc, act_cc = expected.cost_center.strip(), actual.cost_center.strip()
    if expected.cost_center_skip_reason or not exp_cc:
        reason = expected.cost_center_skip_reason or "无参考成本中心，跳过核对"
        if act_cc:
            reason = f"{reason}（ERP 当前：{act_cc}）"
        checks.append(CheckItem("cost_center", "8. Cost Center Account（成本中心）", "", act_cc, CheckStatus.SKIPPED, reason))
    elif not act_cc:
        checks.append(CheckItem("cost_center", "8. Cost Center Account（成本中心）", exp_cc, "", CheckStatus.MISSING, "ERP 成本中心为空"))
    elif _squash(exp_cc) == _squash(act_cc) or _squash(exp_cc) in _squash(act_cc) or _squash(act_cc) in _squash(exp_cc):
        checks.append(CheckItem("cost_center", "8. Cost Center Account（成本中心）", exp_cc, act_cc, CheckStatus.MATCH))
    else:
        checks.append(CheckItem("cost_center", "8. Cost Center Account（成本中心）", exp_cc, act_cc, CheckStatus.MISMATCH, "成本中心与原发票文件夹不一致"))

    # 9. Document Viewer（PDF 附件：只核对是否存在且发票号一致）
    if not actual.attachment_present:
        checks.append(
            CheckItem(
                "attachment",
                "9. Document Viewer（PDF 附件）",
                exp_inv or "已附原发票 PDF",
                "无附件",
                CheckStatus.MISSING,
                "未检测到 PDF 附件（弹出选文件框或空窗口）",
            )
        )
    elif not exp_inv:
        checks.append(
            CheckItem(
                "attachment",
                "9. Document Viewer（PDF 附件）",
                "",
                actual.attachment_invoice_no or "有附件",
                CheckStatus.MISSING,
                "原发票未识别出发票号，无法核对附件",
            )
        )
    elif not actual.attachment_invoice_no.strip():
        checks.append(
            CheckItem(
                "attachment",
                "9. Document Viewer（PDF 附件）",
                exp_inv,
                "有附件(未识别出发票号)",
                CheckStatus.MISMATCH,
                "已检测到 PDF 附件，但未能识别出附件内发票号，需人工确认",
            )
        )
    elif _norm_alnum(exp_inv) == _norm_alnum(actual.attachment_invoice_no):
        checks.append(
            CheckItem(
                "attachment",
                "9. Document Viewer（PDF 附件）",
                exp_inv,
                actual.attachment_invoice_no,
                CheckStatus.MATCH,
            )
        )
    elif _glyph_key(exp_inv) == _glyph_key(actual.attachment_invoice_no):
        checks.append(
            CheckItem(
                "attachment",
                "9. Document Viewer（PDF 附件）",
                exp_inv,
                actual.attachment_invoice_no,
                CheckStatus.MATCH,
                GLYPH_NOTE,
            )
        )
    elif _same_digits_ignoring_zeros(exp_inv, actual.attachment_invoice_no):
        checks.append(
            CheckItem(
                "attachment",
                "9. Document Viewer（PDF 附件）",
                exp_inv,
                actual.attachment_invoice_no,
                CheckStatus.MATCH,
                ZERO_NOTE,
            )
        )
    else:
        checks.append(
            CheckItem(
                "attachment",
                "9. Document Viewer（PDF 附件）",
                exp_inv,
                actual.attachment_invoice_no,
                CheckStatus.MISMATCH,
                "Document Viewer 附件里的发票号与原发票不一致",
            )
        )

    return checks


def all_checks_passed(checks: list[CheckItem]) -> bool:
    """全部 9 项均为「一致」或「已跳过」时才允许执行发布。"""
    if not checks:
        return False
    allowed = {CheckStatus.MATCH, CheckStatus.SKIPPED}
    return all(c.status in allowed for c in checks)

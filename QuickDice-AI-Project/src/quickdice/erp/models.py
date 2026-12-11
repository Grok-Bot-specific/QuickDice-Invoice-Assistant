"""Pure ERP payload types.  No UI automation or database access lives here."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal
from enum import StrEnum
import json
import re
import unicodedata
from typing import Any


def clean_text(value: Any) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(value or ""))).strip()


def clean_identity(value: Any) -> str:
    return clean_text(value).casefold()


def decimal_text(value: Any) -> Decimal | None:
    text = clean_text(value).replace(",", "")
    # 票面常把货币单位写进数字里（'550.00 SR'、'1.30SAR'）。
    # 只保留数字、小数点和正负号，否则 Decimal 解析失败→拿到 None→粘贴时把
    # '550.00 SR' 原样塞进 UnitPrice，ERP 报「所需类型是 Decimal」（2026-11-21 实测）。
    text = re.sub(r"[^\d.\-+]", "", text)
    if not text:
        return None
    try:
        number = Decimal(text)
    except Exception:
        return None
    return number if number.is_finite() else None


class ErpJobStatus(StrEnum):
    DRAFT = "DRAFT"
    PREFLIGHT_OK = "PREFLIGHT_OK"
    FILLED = "FILLED"
    ITEMS_IMPORTED = "ITEMS_IMPORTED"
    VERIFIED = "VERIFIED"
    ATTACHED = "ATTACHED"
    SAVED = "SAVED"
    VOUCHER_VERIFIED = "VOUCHER_VERIFIED"
    COMPLETE = "COMPLETE"
    PAUSED = "PAUSED"
    DUPLICATE = "DUPLICATE"
    SAVE_UNCLEAR = "SAVE_UNCLEAR"


@dataclass(frozen=True)
class ErpLine:
    row: int
    description: str
    code: str
    code_source: str
    unit: str
    quantity: Decimal
    unit_price: Decimal
    stock_group: str
    uom: int = 1

    def to_dict(self) -> dict:
        return {
            "row": self.row,
            "description": self.description,
            "code": self.code,
            "code_source": self.code_source,
            "unit": self.unit,
            "quantity": str(self.quantity),
            "unit_price": str(self.unit_price),
            "stock_group": self.stock_group,
            "uom": self.uom,
        }


@dataclass(frozen=True)
class ErpInvoicePayload:
    company_id: int
    company_name: str
    source_pdf: str
    source_sha256: str
    export_identity: str
    supplier_name: str
    supplier_account: str
    supplier_vat: str
    invoice_no: str
    invoice_date: date
    supply_date: date
    voucher_date: date
    effective_date: date
    due_date: date
    currency: str
    amount_before_tax: Decimal
    vat_amount: Decimal
    invoice_total: Decimal
    purchase_account: str
    cost_center: str
    lines: tuple[ErpLine, ...]
    import_file: str = ""
    financial_reviewed: bool = False
    review: dict[str, Any] = field(default_factory=dict)
    matching: dict[str, str] = field(default_factory=dict)
    # 供应商主数据明细（票面字段）：建档/补齐 Ledger Account 时用
    supplier_details: dict[str, str] = field(default_factory=dict)

    def invoice_key(self) -> str:
        supplier = self.supplier_vat or self.supplier_name
        return "|".join((clean_identity(supplier), clean_identity(self.invoice_no), self.invoice_date.isoformat()))

    def to_dict(self) -> dict:
        data = asdict(self)
        for key in ("invoice_date", "supply_date", "voucher_date", "effective_date", "due_date"):
            data[key] = getattr(self, key).isoformat()
        data["amount_before_tax"] = str(self.amount_before_tax)
        data["vat_amount"] = str(self.vat_amount)
        data["invoice_total"] = str(self.invoice_total)
        data["lines"] = [line.to_dict() for line in self.lines]
        data["invoice_key"] = self.invoice_key()
        return data

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True)


@dataclass(frozen=True)
class ErpIssue:
    field: str
    message: str
    row: int | None = None
    severity: str = "error"

    def to_dict(self) -> dict:
        return asdict(self)


class PreflightError(ValueError):
    def __init__(self, issues: list[ErpIssue]):
        self.issues = issues
        super().__init__("; ".join(issue.message for issue in issues) or "ERP preflight failed")


@dataclass(frozen=True)
class ErpReadback:
    header: dict[str, str] = field(default_factory=dict)
    lines: tuple[dict[str, str], ...] = ()
    voucher_no: str = ""
    attachments: tuple[str, ...] = ()
    pages: tuple[str, ...] = ()
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ErpRunResult:
    job_id: str
    status: str
    voucher_no: str = ""
    issues: tuple[ErpIssue, ...] = ()
    readback: ErpReadback | None = None
    message: str = ""

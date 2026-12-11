"""核心数据模型：原发票标准答案、ERP 读取快照、核对差异项与单票核对结果。"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class InspectMode(str, Enum):
    AUDIT_ONLY = "audit_only"       # 纯核对，只看不改，出 DOCX 报告
    AUDIT_AND_FIX = "audit_and_fix" # 核对并自动纠错


class CheckStatus(str, Enum):
    MATCH = "一致"
    FIXED = "已自动修正"
    MISMATCH = "有差异"
    MISSING = "缺失"
    SKIPPED = "已跳过"
    NEEDS_MANUAL = "需人工处理"
    LOCKED = "已锁定(只查不改)"


@dataclass
class LineItemData:
    row_no: int = 0
    item_code: str = ""
    description: str = ""
    unit: str = ""
    qty: str = ""
    unit_price: str = ""
    discount: str = "0"
    amount: str = ""
    vat_desc: str = ""
    vat: str = ""
    total: str = ""
    stock_group: str = ""


@dataclass
class SupplierDetailsData:
    """Create / Edit Ledger Account → Supplier Details 字段。"""
    supplier_name_en: str = ""
    supplier_name_ar: str = ""
    supplier_vat: str = ""
    other_id_type: str = ""
    supplier_other_id: str = ""
    street_en: str = ""
    street_ar: str = ""
    additional_address_en: str = ""
    additional_address_ar: str = ""
    building_number: str = ""
    city_en: str = ""
    city_ar: str = ""
    additional_number: str = ""
    province_en: str = ""
    province_ar: str = ""
    postal_code: str = ""
    district_en: str = ""
    district_ar: str = ""
    country_code: str = ""


@dataclass
class InvoiceExpected:
    """从原发票 PDF + 参考表 + 业务规则算出的「标准答案」。"""
    pdf_path: str
    pdf_sha256: str = ""
    folder_name: str = ""
    filename: str = ""
    voucher_no: str = ""          # 完整凭证号，如 PUR-2026-012356
    voucher_source: str = ""      # full / suffix_expanded / missing
    invoice_no: str = ""
    voucher_date: str = ""        # YYYY-MM-DD
    invoice_date: str = ""        # YYYY-MM-DD
    supply_date: str = ""         # YYYY-MM-DD
    effective_date: str = ""      # YYYY-MM-DD
    due_date: str = ""            # YYYY-MM-DD
    supplier_code: str = ""
    supplier_name: str = ""
    supplier_vat: str = ""
    supplier_details: SupplierDetailsData = field(default_factory=SupplierDetailsData)
    purchase_account: str = ""
    cost_center: str = ""
    cost_center_skip_reason: str = ""  # 无表或文件夹不像时填写原因，核对时跳过
    lines: list[LineItemData] = field(default_factory=list)
    amount_total: str = ""        # 票面税前（不做强制核对，仅作宽松参考）
    vat_total: str = ""           # 票面 VAT 合计
    grand_total: str = ""         # 票面含税总金额
    reading_direction: str = "auto"  # ltr / rtl / auto
    rotation_applied: int = 0     # 转正角度 0/90/180/270
    recognized: bool = False
    qr_warnings: list[str] = field(default_factory=list)
    lines_overridden: bool = False  # 明细来自人工核定（对照 PDF 确认过）：比对时数量、单价也要严比
    supplier_overridden: bool = False  # 供应商代码来自人工核定：只有这种才允许改凭证的 Supplier Code


@dataclass
class ErpSnapshot:
    """从 ERP VAT Purchase Edit Form / Ledger Account / Document Viewer 读到的实际值。"""
    voucher_no: str = ""
    invoice_no: str = ""
    voucher_date: str = ""
    invoice_date: str = ""
    supply_date: str = ""
    supplier_code: str = ""
    supplier_name: str = ""
    supplier_vat: str = ""
    supplier_details: SupplierDetailsData = field(default_factory=SupplierDetailsData)
    effective_date: str = ""
    due_date: str = ""
    purchase_account: str = ""
    cost_center: str = ""
    lines: list[LineItemData] = field(default_factory=list)
    amount_total: str = ""
    vat_total: str = ""
    grand_total: str = ""
    attachment_present: bool | None = False  # None = 读附件出错、状态未知（不判无附件、不补传）
    attachment_invoice_no: str = ""  # Document Viewer 附件里识别出的发票号
    is_locked: bool = False          # 已审核/已过账锁定（只查不改）
    lock_reason: str = ""


@dataclass
class CheckItem:
    """单项核对结果。"""
    key: str
    label: str
    expected: str
    actual: str
    status: CheckStatus
    detail: str = ""
    fixable: bool = False
    fixed_value: str = ""


@dataclass
class InspectResult:
    """单张发票的完整核对/纠错结果。"""
    voucher_no: str
    invoice_no: str
    pdf_path: str
    mode: str
    overall_status: str           # 通过 / 已自动纠错 / 存在差异 / 需人工处理 / 失败
    checks: list[CheckItem] = field(default_factory=list)
    actions_taken: list[str] = field(default_factory=list)
    line_retry_count: int = 0
    saved_to_erp: bool = False
    screenshots: list[str] = field(default_factory=list)
    error: str = ""
    checked_at: str = ""

    def mismatch_count(self) -> int:
        bad = {CheckStatus.MISMATCH, CheckStatus.MISSING, CheckStatus.NEEDS_MANUAL, CheckStatus.LOCKED}
        return sum(1 for c in self.checks if c.status in bad)

    def fixed_count(self) -> int:
        return sum(1 for c in self.checks if c.status == CheckStatus.FIXED)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["checks"] = [
            {**asdict(c), "status": c.status.value} for c in self.checks
        ]
        return data

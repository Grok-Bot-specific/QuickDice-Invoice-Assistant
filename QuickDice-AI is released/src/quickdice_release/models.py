"""核心数据模型：原发票标准答案、ERP 读取快照、9 项核对结果与单票发布结果。"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class CheckStatus(str, Enum):
    MATCH = "一致"
    MISMATCH = "有差异"
    MISSING = "缺失"
    SKIPPED = "已跳过"
    ALREADY_RELEASED = "已发布(跳过)"


@dataclass
class InvoiceExpected:
    """从原发票 PDF + 参考表 + 业务规则算出的 9 项「标准答案」。"""
    pdf_path: str
    pdf_sha256: str = ""
    folder_name: str = ""
    filename: str = ""
    voucher_no: str = ""          # 完整凭证号，如 PUR-2026-018804
    voucher_source: str = ""      # full / suffix_expanded / missing
    invoice_no: str = ""
    voucher_date: str = ""        # YYYY-MM-DD
    invoice_date: str = ""        # YYYY-MM-DD
    supply_date: str = ""         # YYYY-MM-DD
    effective_date: str = ""      # YYYY-MM-DD
    due_date: str = ""            # YYYY-MM-DD
    purchase_account: str = ""
    cost_center: str = ""
    cost_center_skip_reason: str = ""  # 无表或文件夹不像时填写原因，核对时跳过
    reading_direction: str = "auto"    # ltr / rtl / mixed / auto
    rotation_applied: int = 0          # 转正角度 0/90/180/270
    recognized: bool = False


@dataclass
class ErpSnapshot:
    """从 ERP VAT Purchase Edit Form / Document Viewer 读到的 9 项实际值与发布状态。"""
    voucher_no: str = ""
    invoice_no: str = ""
    voucher_date: str = ""
    invoice_date: str = ""
    supply_date: str = ""
    effective_date: str = ""
    due_date: str = ""
    purchase_account: str = ""
    cost_center: str = ""
    attachment_present: bool = False
    attachment_invoice_no: str = ""  # Document Viewer 附件里识别出的发票号
    already_released: bool = False   # 底栏按钮已变灰（已发布/已过账）
    release_state_note: str = ""


@dataclass
class CheckItem:
    """单项核对结果。"""
    key: str
    label: str
    expected: str
    actual: str
    status: CheckStatus
    detail: str = ""


@dataclass
class ReleaseResult:
    """单张发票的完整 9 项核对与发布结果。"""
    voucher_no: str
    invoice_no: str
    pdf_path: str
    overall_status: str  # 已发布 / 已发布(跳过) / 核对不通过-未发布 / 发布异常 / 失败
    checks: list[CheckItem] = field(default_factory=list)
    actions_taken: list[str] = field(default_factory=list)
    released: bool = False
    already_released: bool = False
    error: str = ""
    checked_at: str = ""

    def mismatch_count(self) -> int:
        bad = {CheckStatus.MISMATCH, CheckStatus.MISSING}
        return sum(1 for c in self.checks if c.status in bad)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["checks"] = [
            {**asdict(c), "status": c.status.value} for c in self.checks
        ]
        return data

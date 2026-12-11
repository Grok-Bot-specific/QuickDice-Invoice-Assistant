"""Fail-closed checks before any ERP form is touched."""
from __future__ import annotations

from datetime import date
from hashlib import sha256
from pathlib import Path
import re

from ..domain import CompanyConfig
from .models import ErpInvoicePayload, ErpIssue
from .repository import ErpRepository


def _error(issues: list[ErpIssue], field: str, message: str, row: int | None = None) -> None:
    issues.append(ErpIssue(field=field, message=message, row=row))


def check(payload: ErpInvoicePayload, *, config: CompanyConfig | None = None,
          repo: ErpRepository | None = None) -> list[ErpIssue]:
    issues: list[ErpIssue] = []
    if payload.company_id <= 0:
        _error(issues, "company", "公司 ID 无效")
    if not payload.company_name.strip():
        _error(issues, "company", "公司名称为空")
    if not payload.export_identity.strip():
        _error(issues, "export_identity", "缺少导出身份")
    if not payload.import_file or not Path(payload.import_file).is_file():
        _error(issues, "import_file", "缺少可供 ERP 导入的 Excel 文件")
    source = Path(payload.source_pdf)
    if not source.is_file():
        _error(issues, "source_pdf", "原 PDF 不存在")
    else:
        actual = sha256(source.read_bytes()).hexdigest()
        if actual != payload.source_sha256:
            _error(issues, "source_pdf", "原 PDF 哈希已变化")
        if config and config.invoice_root:
            try:
                root = Path(config.invoice_root).resolve(strict=True)
                if not source.resolve(strict=True).is_relative_to(root):
                    _error(issues, "source_pdf", "PDF 不在当前公司发票目录")
            except (OSError, ValueError):
                _error(issues, "invoice_root", "公司发票目录不可用")
    if not re.fullmatch(r"[0-9a-f]{64}", payload.source_sha256):
        _error(issues, "source_sha256", "PDF SHA-256 格式无效")

    for field in ("supplier_name", "supplier_account", "purchase_account", "cost_center", "invoice_no", "currency"):
        if not str(getattr(payload, field, "")).strip():
            _error(issues, field, f"{field} 为空")
    for field, label in (("supplier", "供应商"), ("purchase_account", "采购科目"), ("cost_center", "成本中心")):
        status = (payload.matching or {}).get(field, "missing")
        if status not in {"exact", "manual"}:
            _error(issues, field, f"{label}未匹配或存在歧义（{status}）")

    if payload.invoice_total <= 0:
        _error(issues, "invoice_total", "发票总额必须大于 0")
    if payload.amount_before_tax < 0 or payload.vat_amount < 0:
        _error(issues, "totals", "税前金额和税额不能为负")
    # Invoice figures are authoritative: a computed mismatch is reported by the
    # review layer but never blocks the ERP payload.
    if payload.invoice_date > payload.due_date:
        _error(issues, "dates", "发票日期晚于到期日")

    # 扫描件年份极易读错（实测 2026 被读成 2016），静默写进 ERP 就是错误凭证日期。
    # 与当前年份相差超过 2 年一律阻断，交给人工/修正数据确认。
    today = date.today()
    if abs(payload.invoice_date.year - today.year) > 2:
        _error(issues, "invoice_date",
               f"发票日期年份可疑：{payload.invoice_date.isoformat()}（疑似扫描件年份误读）")


    if not payload.lines:
        _error(issues, "items", "没有商品行")
    seen: set[int] = set()
    for line in payload.lines:
        if line.row in seen:
            _error(issues, "items", "商品行号重复", line.row)
        seen.add(line.row)
        if not line.description.strip():
            _error(issues, "description", "Description 为空", line.row)
        if not line.unit.strip():
            _error(issues, "unit", "Unit 为空；不能把尺寸当交易单位", line.row)
        if line.quantity <= 0:
            _error(issues, "quantity", "数量必须大于 0", line.row)
        if line.unit_price < 0:
            _error(issues, "unit_price", "单价不能为负", line.row)
        if not line.stock_group.strip():
            _error(issues, "stock_group", "未选择 Stock Group", line.row)
        if not line.code.strip():
            if line.code_source == "absent":
                _error(issues, "code", "票面 Code 为空；需确认无 Code 并按 Stock Group 生成 GSCode", line.row)
            else:
                _error(issues, "code", f"Code 状态为 {line.code_source}，不能进入 ERP", line.row)

    if repo is not None:
        duplicate = repo.find_by_invoice_key(payload.company_id, payload.invoice_key())
        if duplicate and not (
            duplicate.get("document_sha") == payload.source_sha256
            and duplicate.get("export_identity") == payload.export_identity
        ):
            _error(issues, "duplicate", "同一供应商发票号/日期已有 ERP 任务")
        if repo.voucher_exists(payload.company_id, payload.invoice_key()):
            _error(issues, "duplicate", "同一发票已有已核实凭证")
    return issues


def require_clean(payload: ErpInvoicePayload, *, config: CompanyConfig | None = None,
                  repo: ErpRepository | None = None) -> None:
    from .models import PreflightError
    issues = check(payload, config=config, repo=repo)
    if issues:
        raise PreflightError(issues)

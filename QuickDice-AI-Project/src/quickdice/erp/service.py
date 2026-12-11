"""One ERP invoice at a time, with explicit save authorization and readback checks."""
from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

from ..domain import CompanyConfig
from ..storage import Store
from .adapter import ErpAdapter, ErpSaveUncertain
from .models import ErpInvoicePayload, ErpIssue, ErpJobStatus, ErpReadback, ErpRunResult, PreflightError
from .payload import parse_date
from .preflight import check
from .repository import ErpRepository
from .rules import apply_stock_rules
from .state import require_terminal, transition


class ErpService:
    def __init__(self, store: Store, config: CompanyConfig, *, repo: ErpRepository | None = None):
        self.store = store
        self.config = config
        self.repo = repo or ErpRepository(store)

    def preflight(self, payload: ErpInvoicePayload) -> list[ErpIssue]:
        return check(payload, config=self.config, repo=self.repo)

    def _assign_codes(self, payload: ErpInvoicePayload) -> ErpInvoicePayload:
        missing = [line for line in payload.lines if not line.code and line.code_source == "absent"]
        if not missing:
            return payload
        from ..export_codes import reserve
        lines = list(payload.lines)
        for group in sorted({line.stock_group for line in missing if line.stock_group}):
            candidate = {"items": [line.to_dict() for line in lines]}
            details = [{"row": line.row, "code_source": line.code_source} for line in lines]
            assigned = reserve(self.store, payload.company_id, payload.source_sha256, candidate, details, group)
            if not assigned:
                continue
            lines = [
                replace(line, code=assigned[line.row], code_source="generated")
                if line.row in assigned else line
                for line in lines
            ]
        return replace(payload, lines=tuple(lines))

    def run(self, payload: ErpInvoicePayload, adapter: ErpAdapter, *, allow_save: bool = False,
            test_company: bool = False, actor: str = "") -> ErpRunResult:
        if not allow_save:
            raise PermissionError("真实 ERP 保存需要显式 --confirm-save")
        if not test_company:
            raise PermissionError("ERP 试点只允许测试公司")
        payload = apply_stock_rules(self.store, payload)
        existing_job = self.repo.find_job(payload.company_id, payload.source_sha256, payload.export_identity)
        if existing_job and require_terminal(existing_job["status"]):
            return ErpRunResult(job_id=existing_job["id"], status=existing_job["status"],
                                voucher_no=existing_job.get("voucher_no", ""),
                                message="ERP 任务已处于终态，未重复执行")
        issues = self.preflight(payload)
        if issues and all(issue.field == "code" for issue in issues):
            payload = self._assign_codes(payload)
            issues = self.preflight(payload)
        if issues:
            raise PreflightError(issues)

        job = self.repo.create_job(payload)
        job_id = job["id"]
        current = ErpJobStatus(job["status"])
        if require_terminal(current):
            return ErpRunResult(job_id=job_id, status=str(current), voucher_no=job.get("voucher_no", ""),
                                message="ERP 任务已处于终态，未重复执行")
        if current is ErpJobStatus.PAUSED:
            return ErpRunResult(job_id=job_id, status=current, voucher_no=job.get("voucher_no", ""),
                                message="ERP 任务已暂停；需人工核对现场后恢复，未自动重开")
        if current is not ErpJobStatus.DRAFT and current is not ErpJobStatus.PREFLIGHT_OK:
            return ErpRunResult(job_id=job_id, status=current, voucher_no=job.get("voucher_no", ""),
                                message="ERP 任务停在中间步骤；需人工核对现场后恢复，未自动重开")

        self.repo.event(job_id, "INFO", "PREFLIGHT", "preflight passed", actor=actor)
        if current is ErpJobStatus.DRAFT:
            current = self._advance(job_id, current, ErpJobStatus.PREFLIGHT_OK, actor)
        try:
            adapter.connect(payload.company_name)
            existing = adapter.find_existing(payload.invoice_key())
            if existing:
                self.repo.update_status(job_id, ErpJobStatus.DUPLICATE, error_code="DUPLICATE_INVOICE", voucher_no=existing)
                self.repo.event(job_id, "WARNING", "DUPLICATE", "ERP already contains this invoice", voucher_no=existing)
                return ErpRunResult(job_id=job_id, status=ErpJobStatus.DUPLICATE, voucher_no=existing,
                                    message="ERP 已存在同一发票，停止保存")
            adapter.open_purchase_form()
            adapter.fill_header(payload)
            current = self._advance(job_id, current, ErpJobStatus.FILLED, actor)
            header_issues = verify_header(payload, adapter.read_back())
            blocking = [issue for issue in header_issues if issue.severity == "error"]
            for issue in header_issues:
                if issue.severity != "error":
                    self.repo.event(job_id, "WARNING", "READBACK", issue.message, actor=actor)
            if blocking:
                self.repo.pause(job_id, current, "发票头读回不一致")
                return ErpRunResult(job_id=job_id, status=ErpJobStatus.PAUSED, issues=tuple(blocking),
                                    message="发票头读回不一致，已暂停")
            adapter.import_items(payload)
            current = self._advance(job_id, current, ErpJobStatus.ITEMS_IMPORTED, actor)
            line_issues = verify_lines(payload, adapter.read_back())
            if line_issues:
                self.repo.pause(job_id, current, "商品行读回不一致")
                return ErpRunResult(job_id=job_id, status=ErpJobStatus.PAUSED, issues=tuple(line_issues),
                                    message="商品行读回不一致，已暂停")
            current = self._advance(job_id, current, ErpJobStatus.VERIFIED, actor)
            adapter.attach_pdf(payload)
            current = self._advance(job_id, current, ErpJobStatus.ATTACHED, actor)
            try:
                voucher = adapter.save()
            except ErpSaveUncertain as exc:
                self.repo.update_status(job_id, ErpJobStatus.SAVE_UNCLEAR, error_code="SAVE_UNCLEAR")
                self.repo.event(job_id, "ERROR", "SAVE", str(exc))
                return ErpRunResult(job_id=job_id, status=ErpJobStatus.SAVE_UNCLEAR,
                                    message=f"保存状态不明确，禁止自动重试：{exc}")
            current = self._advance(job_id, current, ErpJobStatus.SAVED, actor, voucher_no=voucher)
            self.repo.record_voucher(payload.company_id, voucher, payload.invoice_key(), payload.source_sha256)
            current = self._advance(job_id, current, ErpJobStatus.VOUCHER_VERIFIED, actor)
            final = adapter.read_back()
            if final.voucher_no and final.voucher_no != voucher:
                self.repo.pause(job_id, current, "保存后凭证号读回不一致")
                return ErpRunResult(job_id=job_id, status=ErpJobStatus.PAUSED, voucher_no=voucher,
                                    issues=(ErpIssue("voucher_no", "保存后凭证号读回不一致"),),
                                    message="凭证号读回不一致，已暂停")
            adapter.close(save=True)
            current = self._advance(job_id, current, ErpJobStatus.COMPLETE, actor)
            return ErpRunResult(job_id=job_id, status=current, voucher_no=voucher, readback=final,
                                message="ERP 单票保存完成")
        except PreflightError:
            raise
        except Exception as exc:
            self.repo.pause(job_id, current, f"ERP 执行异常：{exc}")
            return ErpRunResult(job_id=job_id, status=ErpJobStatus.PAUSED,
                                issues=(ErpIssue("erp", str(exc)),), message="ERP 执行异常，已暂停")

    def _advance(self, job_id: str, current: ErpJobStatus, target: ErpJobStatus, actor: str,
                 voucher_no: str = "") -> ErpJobStatus:
        status = transition(current, target)
        self.repo.update_status(job_id, status, voucher_no=voucher_no)
        self.repo.event(job_id, "INFO", "TRANSITION", f"{current} -> {status}", actor=actor)
        return status


def _same_date(left: str, right: str) -> bool:
    try:
        return parse_date(left) == parse_date(right)
    except ValueError:
        return str(left).strip() == str(right).strip()


def _same_number(left, right) -> bool:
    try:
        return Decimal(str(left).replace(",", "")) == Decimal(str(right).replace(",", ""))
    except Exception:
        return str(left).strip() == str(right).strip()


REQUIRED_HEADER_FIELDS = (
    "supplier_account", "supplier_vat", "invoice_no", "currency",
    "purchase_account", "cost_center",
    "invoice_date", "supply_date", "voucher_date", "effective_date", "due_date",
    "amount_before_tax", "vat_amount", "invoice_total",
)


def _normalize_name(value) -> str:
    text = str(value or "").upper()
    for char in ".,()[]{}'-_/\\&":
        text = text.replace(char, " ")
    return " ".join(text.split())


def verify_header(payload: ErpInvoicePayload, readback: ErpReadback) -> list[ErpIssue]:
    observed = readback.header or {}
    strict = {
        "supplier_account": payload.supplier_account,
        "supplier_vat": payload.supplier_vat,
        "invoice_no": payload.invoice_no,
        "currency": payload.currency,
        "purchase_account": payload.purchase_account,
        "cost_center": payload.cost_center,
    }
    issues = []
    for key, value in strict.items():
        if key not in observed:
            issues.append(ErpIssue(key, f"ERP 读回缺少 {key}"))
        elif str(observed[key]).strip() != str(value).strip():
            issues.append(ErpIssue(key, f"ERP 读回不一致：{observed[key]} != {value}"))
    # 供应商名称由 ERP 依据供应商代码带出，写法可能与票面不同，只提示不阻断。
    if payload.supplier_name and observed.get("supplier_name"):
        if _normalize_name(observed["supplier_name"]) != _normalize_name(payload.supplier_name):
            issues.append(ErpIssue(
                "supplier_name",
                f"供应商名称与票面写法不同（不阻断）：{observed['supplier_name']} != {payload.supplier_name}",
                severity="warning",
            ))
    for key, value in (("invoice_date", payload.invoice_date), ("supply_date", payload.supply_date),
                       ("voucher_date", payload.voucher_date), ("effective_date", payload.effective_date),
                       ("due_date", payload.due_date)):
        if key not in observed:
            issues.append(ErpIssue(key, f"ERP 读回缺少 {key}"))
        elif not _same_date(observed[key], value.isoformat()):
            issues.append(ErpIssue(key, f"ERP 日期读回不一致：{observed[key]} != {value}"))
    for key, value in (("amount_before_tax", payload.amount_before_tax), ("vat_amount", payload.vat_amount),
                       ("invoice_total", payload.invoice_total)):
        if key not in observed:
            issues.append(ErpIssue(key, f"ERP 读回缺少 {key}"))
        elif not _same_number(observed[key], value):
            issues.append(ErpIssue(key, f"ERP 金额读回不一致：{observed[key]} != {value}"))
    return issues


def verify_lines(payload: ErpInvoicePayload, readback: ErpReadback) -> list[ErpIssue]:
    observed = list(readback.lines or ())
    if len(observed) != len(payload.lines):
        return [ErpIssue("items", f"ERP 商品行数不一致：{len(observed)} != {len(payload.lines)}")]
    issues = []
    for expected, actual in zip(payload.lines, observed):
        # The voucher grid has UnitRateMethod, not a unit text, so unit is checked in the
        # Inventory List instead of here.
        for key in ("description", "code"):
            if str(actual.get(key, "")).strip() != str(getattr(expected, key)).strip():
                issues.append(ErpIssue(key, f"第 {expected.row} 行 {key} 被覆盖或清空", expected.row))
        if not _same_number(actual.get("quantity"), expected.quantity):
            issues.append(ErpIssue("quantity", f"第 {expected.row} 行数量不一致", expected.row))
        if not _same_number(actual.get("unit_price"), expected.unit_price):
            issues.append(ErpIssue("unit_price", f"第 {expected.row} 行单价不一致", expected.row))
    return issues

"""Local simulation orchestrator; knows no ERP window, database or network API."""
from __future__ import annotations

from dataclasses import asdict, replace
from datetime import date
from hashlib import sha256
import json
import os
from pathlib import Path
from threading import Event
from typing import Callable
from uuid import uuid4

from .domain import CompanyConfig, TaskStatus, apply_dates
from .errors import ErrorCode
from .excel import export_items
from .recognition import SimulatedRecognizer
from .references import load_references, match_exact
from .scanner import mirrored_path, scan_invoices, validate_output
from .storage import Store


def atomic_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class DryRunService:
    def __init__(self, store: Store):
        self.store = store

    def scan(self, company_id: int, config: CompanyConfig) -> dict:
        config.validate()
        if not config.invoice_root.strip():
            raise ValueError("请选择原始发票根目录")
        invoices = scan_invoices(Path(config.invoice_root))
        added = self.store.enqueue(company_id, Path(config.invoice_root), invoices)
        self.store.log(company_id, f"本地只读扫描：发现 {len(invoices)} 个 PDF，新增 {added} 个模拟任务")
        return {"found": len(invoices), "added": added}

    def recover(self, task_id: str, *, manual: bool = False) -> bool:
        task = self.store.task(task_id)
        rule = next((r for r in self.store.recovery_rules(task["company_id"]) if r.code == task["error_code"]), None)
        if manual and task["status"] in {TaskStatus.PAUSED, TaskStatus.ERROR}:
            self.store.transition(task_id, TaskStatus.QUEUED, "人工复核后重新排队（仅模拟）")
            return True
        if task["status"] != TaskStatus.ERROR:
            return False
        if rule and rule.enabled and rule.strategy == "retry_simulated" and task["retries"] < rule.max_retries:
            self.store.transition(task_id, TaskStatus.RECOVERING, "执行模拟恢复；未触碰 ERP")
            self.store.transition(task_id, TaskStatus.QUEUED, "模拟恢复通过，重用已有编号预约", increment_retry=True)
            return True
        self.store.transition(task_id, TaskStatus.PAUSED, "按规则暂停，等待人工复核", task["error_code"])
        return False

    def run(self, company_id: int, config: CompanyConfig, *, original_date: date,
            stock_group: str = "Goods", inject_error: str = "", stop: Event | None = None,
            progress: Callable[[int, int], None] | None = None) -> dict:
        config.validate()
        if not config.invoice_root or not config.output_root:
            raise ValueError("请先配置发票根目录和分析结果目录")
        root = Path(config.invoice_root).resolve(strict=True)
        output = validate_output(Path(config.output_root), root,
                                 Path(config.reference_root) if config.reference_root else None)
        if config.template_path and not Path(config.template_path).is_file():
            raise ValueError("指定的 Excel 模板不存在")
        references = load_references(Path(config.reference_root)) if config.reference_root else None
        if references:
            for warning in references.warnings:
                self.store.log(company_id, warning, "WARNING", "REFERENCE_MISSING")
        recognizer = SimulatedRecognizer(original_date, stock_group)
        batch_id = uuid4().hex
        batch_dir = output / f"company-{company_id}" / f"DRY-RUN-{batch_id}"
        if not batch_dir.resolve().is_relative_to(output):
            raise ValueError("结果批次路径通过链接越界，请选择普通本地结果目录")
        pending = [task for task in self.store.tasks(company_id)
                   if task["status"] == TaskStatus.QUEUED and Path(task["scan_root"]).resolve() == root]
        completed, failed = 0, 0
        used_error = False
        for index, task in enumerate(pending, start=1):
            if stop and stop.is_set():
                break
            task_id = task["id"]
            self.store.transition(task_id, TaskStatus.RUNNING, "开始 Dry Run；发票字段为合成演示数据")
            try:
                if inject_error and not used_error:
                    code = ErrorCode(inject_error)
                    used_error = True
                    self.store.transition(task_id, TaskStatus.ERROR, f"注入模拟异常：{code}", code)
                    if not self.recover(task_id):
                        failed += 1
                        if progress:
                            progress(index, len(pending))
                        continue
                    self.store.transition(task_id, TaskStatus.RUNNING, "恢复后继续模拟")
                source = Path(task["source"]).resolve(strict=True)
                if not source.is_relative_to(root):
                    raise ValueError("发票源路径越界")
                digest = sha256()
                with source.open("rb") as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(chunk)
                if digest.hexdigest() != task["fingerprint"]:
                    raise ValueError("PDF 在扫描后发生变化，请重新扫描，不可使用旧任务")
                invoice = recognizer.recognize(source)
                dates = apply_dates(invoice.invoice_date, config.period, config.target_month)
                items, stock_results = [], []
                for line_index, item in enumerate(invoice.items, start=1):
                    selected, code = self.store.allocate_stock(company_id, task_id, str(line_index), item.stock_group)
                    items.append(replace(item, code=code))
                    stock_results.append({"original_group": item.stock_group, "selected_group": selected,
                                          "gscode": code, "simulated": True})
                relative = Path(task["relative_path"])
                xlsx_path = mirrored_path(batch_dir, relative, ".dryrun.xlsx")
                manifest_path = mirrored_path(batch_dir, relative, ".dryrun.json")
                template = Path(config.template_path) if config.template_path else None
                excel_result = export_items(xlsx_path, items, template)
                cc = match_exact(task["cost_center"], references.cost_centers if references else [])
                supplier = match_exact(invoice.supplier_name, references.suppliers if references else [])
                purchase = match_exact(invoice.purchase_account, references.purchase_accounts if references else [])
                result = {
                    "simulated": True, "mode": "DRY_RUN", "erp_saved": False,
                    "voucher_number": None, "notice": "日期、供应商、商品和金额均为合成模拟数据，不能作为真实录票结果",
                    "source": str(source), "source_sha256": task["fingerprint"],
                    "relative_path": str(relative), "invoice_number": invoice.invoice_number,
                    "dates": dates.to_dict(), "cost_center": asdict(cc),
                    "supplier": asdict(supplier), "purchase_account": asdict(purchase),
                    "stock": stock_results, "items": [asdict(item) for item in items],
                    "excel": excel_result, "config_snapshot": asdict(config),
                    "requires_review": not all(match.matched for match in (cc, supplier, purchase)),
                    "manifest": str(manifest_path),
                }
                atomic_json(manifest_path, result)
                self.store.transition(task_id, TaskStatus.SIMULATED, "模拟完成，未保存真实凭证", result=result)
                completed += 1
            except Exception as exc:
                # A single bad file/config must not lose the rest of the persistent queue.
                self.store.transition(task_id, TaskStatus.ERROR, f"本地模拟失败：{exc}", ErrorCode.CONFIGURATION)
                self.store.transition(task_id, TaskStatus.PAUSED, "已暂停，保留日志和 GSCode 预约", ErrorCode.CONFIGURATION)
                failed += 1
            if progress:
                progress(index, len(pending))
        summary = {"simulated": True, "batch": batch_id, "completed": completed, "paused": failed,
                   "queued_at_start": len(pending), "stopped": bool(stop and stop.is_set()),
                   "output_directory": str(batch_dir) if completed else None}
        if completed:
            atomic_json(batch_dir / "DRY-RUN-SUMMARY.json", summary)
        self.store.log(company_id, f"Dry Run 结束：模拟完成 {completed}，暂停 {failed}；无真实 ERP 操作", context=summary)
        return summary

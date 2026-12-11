"""Read-only preflight/probe CLI for the ERP pilot."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

from ..domain import CompanyConfig
from ..references import load_references
from ..scanner import PROJECT_ROOT
from ..storage import Store
from .adapter import PywinautoErpAdapter
from .models import PreflightError
from .payload import load_batch_invoice
from .preflight import check
from .repository import ErpRepository
from .rules import apply_stock_rules
from .selectors import ErpSelectors, template
from .service import ErpService


def _json(data) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, default=str)


def _company(store: Store, company_id: int) -> str:
    row = next((item for item in store.companies() if item["id"] == company_id), None)
    if not row:
        raise SystemExit(f"公司不存在：{company_id}")
    return row["name"]


def _index_path(store: Store, company_id: int, config: CompanyConfig, explicit: str | None) -> Path:
    if explicit:
        return Path(explicit)
    folder = Path(config.output_root) / ("company-" + sha256(str(company_id).encode()).hexdigest()[:16]) / "fast-seven" / "latest.json"
    if not folder.is_file():
        raise SystemExit(f"找不到批次索引：{folder}")
    return folder


def _load(store: Store, company_id: int, args) -> tuple[CompanyConfig, str, dict]:
    config = store.config(company_id)
    name = _company(store, company_id)
    references = load_references(Path(config.reference_root)) if config.reference_root else None
    loaded = load_batch_invoice(
        index_path=_index_path(store, company_id, config, args.index),
        document_sha=args.document,
        company_id=company_id,
        company_name=name,
        config=config,
        references=references,
        stock_group=getattr(args, "stock_group", ""),
        supplier_override=getattr(args, "supplier_account", ""),
        purchase_override=getattr(args, "purchase_account", ""),
        cost_center_override=getattr(args, "cost_center", ""),
        currency_override=getattr(args, "currency", ""),
    )
    return config, name, loaded


def command_probe(args) -> int:
    try:
        from pywinauto import Desktop
    except ImportError:
        print("pywinauto 未安装；请先在测试环境安装 requirements-erp.txt", file=sys.stderr)
        return 2
    selectors = ErpSelectors.load(args.selectors)
    try:
        window = Desktop(backend="uia").window(title_re=selectors.window_title)
        window.wait("exists ready", timeout=args.timeout)
    except Exception as exc:
        print(f"未找到 QuickDice 窗口：{exc}", file=sys.stderr)
        return 2
    print(window.print_control_identifiers(depth=args.depth))
    return 0


def command_preflight(args) -> int:
    store = Store(args.data_dir / "quickdice.sqlite3")
    config, _name, loaded = _load(store, args.company, args)
    payload = apply_stock_rules(store, loaded["payload"])
    issues = check(payload, config=config, repo=ErpRepository(store))
    data = {"payload": payload.to_dict(), "issues": [issue.to_dict() for issue in issues], "ok": not issues}
    print(_json(data) if args.json else _json(data))
    return 0 if not issues else 1


def command_status(args) -> int:
    store = Store(args.data_dir / "quickdice.sqlite3")
    rows = ErpRepository(store).list_jobs(args.company)
    print(_json(rows))
    return 0


def command_preflight_batch(args) -> int:
    store = Store(args.data_dir / "quickdice.sqlite3")
    config = store.config(args.company)
    name = _company(store, args.company)
    index_path = Path(args.index)
    index = json.loads(index_path.read_text(encoding="utf-8"))
    references = load_references(Path(config.reference_root)) if config.reference_root else None
    repo = ErpRepository(store)
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = []
    for record in index.get("files") or []:
        digest = str(record.get("sha256") or "")
        item = {"sha256": digest, "path": record.get("relative_path") or record.get("source", "")}
        try:
            loaded = load_batch_invoice(
                index_path=index_path,
                document_sha=digest,
                company_id=args.company,
                company_name=name,
                config=config,
                references=references,
                stock_group=args.stock_group,
                supplier_override=args.supplier_account,
                purchase_override=args.purchase_account,
                cost_center_override=args.cost_center,
                currency_override=args.currency,
            )
            payload = loaded["payload"]
            payload = apply_stock_rules(store, payload)
            issues = check(payload, config=config, repo=repo)
            (out_dir / f"{digest[:12]}.json").write_text(
                _json({"payload": payload.to_dict(), "issues": [issue.to_dict() for issue in issues],
                       "ok": not issues}),
                encoding="utf-8",
            )
            item.update(invoice_no=payload.invoice_no, lines=len(payload.lines),
                        issues=len(issues), ok=not issues)
        except Exception as exc:
            item.update(ok=False, error=str(exc))
        summary.append(item)
    print(_json(summary))
    return 0 if all(item.get("ok") for item in summary) else 1


def command_run(args) -> int:
    if not args.confirm_save:
        print("拒绝执行：真实保存必须带 --confirm-save", file=sys.stderr)
        return 2
    if not args.test_company:
        print("拒绝执行：ERP 试点只允许测试公司，必须带 --test-company", file=sys.stderr)
        return 2
    store = Store(args.data_dir / "quickdice.sqlite3")
    config, name, loaded = _load(store, args.company, args)
    payload = loaded["payload"]
    selectors = ErpSelectors.load(args.selectors)
    if not selectors.verified:
        print("拒绝执行：ERP UI 选择器尚未人工验证；先运行 probe 并完成 ERP-UI-MAP.md", file=sys.stderr)
        return 2
    adapter = PywinautoErpAdapter(selectors, timeout=args.timeout, test_company=True)
    try:
        result = ErpService(store, config).run(payload, adapter, allow_save=True, test_company=True, actor=args.actor)
    except PreflightError as exc:
        print(_json({"ok": False, "issues": [issue.to_dict() for issue in exc.issues]}))
        return 1
    print(_json({"ok": result.status == "COMPLETE", "status": result.status, "job_id": result.job_id,
                 "voucher_no": result.voucher_no, "message": result.message,
                 "issues": [issue.to_dict() for issue in result.issues]}))
    return 0 if result.status == "COMPLETE" else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="QuickDice ERP pilot CLI")
    parser.add_argument("--data-dir", type=Path, default=PROJECT_ROOT / "data")
    parser.add_argument("--json", action="store_true", help="保留 JSON 输出")
    sub = parser.add_subparsers(dest="command", required=True)

    probe = sub.add_parser("probe", help="只读读取 QuickDice UIA 控件树")
    probe.add_argument("--selectors", type=Path)
    probe.add_argument("--timeout", type=float, default=10)
    probe.add_argument("--depth", type=int, default=4)
    probe.set_defaults(func=command_probe)

    for name, func in (("preflight", command_preflight), ("run", command_run)):
        subparser = sub.add_parser(name)
        subparser.add_argument("--company", type=int, required=True)
        subparser.add_argument("--document", required=True)
        subparser.add_argument("--index", type=Path)
        subparser.add_argument("--stock-group", default="")
        subparser.add_argument("--supplier-account", default="")
        subparser.add_argument("--purchase-account", default="")
        subparser.add_argument("--cost-center", default="")
        subparser.add_argument("--currency", default="")
        subparser.set_defaults(func=func)
    batch = sub.add_parser("preflight-batch", help="对批次索引里的每张发票生成只读 preflight 报告")
    batch.add_argument("--company", type=int, required=True)
    batch.add_argument("--index", type=Path, required=True)
    batch.add_argument("--output-dir", type=Path, required=True)
    batch.add_argument("--stock-group", default="")
    batch.add_argument("--supplier-account", default="")
    batch.add_argument("--purchase-account", default="")
    batch.add_argument("--cost-center", default="")
    batch.add_argument("--currency", default="")
    batch.set_defaults(func=command_preflight_batch)
    run = sub.choices["run"]
    run.add_argument("--confirm-save", action="store_true")
    run.add_argument("--test-company", action="store_true")
    run.add_argument("--selectors", type=Path)
    run.add_argument("--timeout", type=float, default=10)
    run.add_argument("--actor", default="ERP pilot operator")

    status = sub.add_parser("status")
    status.add_argument("--company", type=int, required=True)
    status.set_defaults(func=command_status)

    template_cmd = sub.add_parser("template", help="输出未验证的选择器模板")
    template_cmd.set_defaults(func=lambda _args: (print(_json(template())), 0)[1])
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())

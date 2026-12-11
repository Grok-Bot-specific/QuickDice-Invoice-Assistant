"""Create synthetic examples in a dedicated workspace, never original folders."""
from __future__ import annotations

from pathlib import Path
from openpyxl import Workbook

from .domain import CompanyConfig, StockRule
from .scanner import PROJECT_ROOT, SOURCE_DIRS, is_within
from .storage import Store


def create_demo(base: Path, store: Store) -> tuple[int, CompanyConfig]:
    import pymupdf
    base = base.resolve()
    for name in SOURCE_DIRS:
        protected = (PROJECT_ROOT / name).resolve()
        if is_within(base, protected) or is_within(protected, base):
            raise ValueError("模拟工作区不能与原始资料目录重叠")
    invoice_folder = base / "invoices" / "DEMO batch" / "DEMO COST CENTER"
    reference = base / "references"
    invoice_folder.mkdir(parents=True, exist_ok=True)
    reference.mkdir(parents=True, exist_ok=True)
    for index in range(1, 4):
        path = invoice_folder / f"SIMULATED-{index:03d}.pdf"
        if not path.exists():
            with pymupdf.open() as pdf:
                page = pdf.new_page()
                page.insert_text((50, 60), f"SIMULATED INVOICE {index:03d} - NOT A REAL INVOICE")
                page.insert_text((50, 90), "Synthetic test data only. Original date: 2026-09-15")
                pdf.save(path)
    tables = {
        "Cost-Centers.xlsx": [["Cost Center Code", "Cost Center"], ["DEMO-CC", "DEMO COST CENTER"]],
        "Purchase-Accounts.xlsx": [["Account Code", "Expenses Ledger"], ["DEMO-PUR", "DEMO PURCHASE (SIMULATED)"]],
        "Suppliers.xlsx": [["Account Code", "Supplier Account/Cash Account", "SupplierVATNo"],
                           ["DEMO-SUP", "DEMO SUPPLIER (SIMULATED)", ""]],
    }
    for name, rows in tables.items():
        path = reference / name
        if not path.exists():
            book = Workbook()
            for row in rows:
                book.active.append(row)
            book.save(path)
            book.close()
    company_id = store.company("DEMO 演示公司（模拟）")
    config = CompanyConfig(invoice_root=str(base / "invoices"), reference_root=str(reference),
                           output_root=str(base / "results"), period="月报", target_month="2026-10")
    store.save_config(company_id, config)
    rules = [StockRule(row["name"], bool(row["enabled"]), row["replacement"], row["start_code"])
             for row in store.stock_rules(company_id)]
    # Do not reset an existing demo sequence on a repeated click.
    rules = [StockRule("Goods", False, "Material", "DEMO0001") if rule.name == "Goods" else rule for rule in rules]
    store.save_stock_rules(company_id, rules)
    store.log(company_id, "载入合成示例：3 张 DEMO PDF；Goods → Material；独立模拟编号 DEMO0001 起")
    return company_id, config

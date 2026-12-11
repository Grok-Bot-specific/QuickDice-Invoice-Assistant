"""Stable ERP control selectors, deliberately unverified until the UI probe is signed off."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import json
from pathlib import Path


@dataclass(frozen=True)
class Selector:
    title: str = ""
    auto_id: str = ""
    control_type: str = ""


@dataclass(frozen=True)
class ErpSelectors:
    verified: bool = False
    version: str = "unverified"
    window_title: str = "QuickDice"
    company: Selector = Selector(title="Company")
    new_invoice: Selector = Selector(title="New")
    supplier: Selector = Selector(title="Supplier")
    supplier_account: Selector = Selector(title="Supplier Code")
    supplier_vat: Selector = Selector(title="VAT No")
    invoice_no: Selector = Selector(title="Invoice No")
    invoice_date: Selector = Selector(title="Invoice Date")
    supply_date: Selector = Selector(title="Supply Date")
    voucher_date: Selector = Selector(title="Voucher Date")
    effective_date: Selector = Selector(title="Effective Date")
    due_date: Selector = Selector(title="Due Date")
    currency: Selector = Selector(title="Currency")
    amount_before_tax: Selector = Selector(title="Amount Before Tax")
    vat_amount: Selector = Selector(title="VAT Amount")
    invoice_total: Selector = Selector(title="Invoice Total")
    purchase_account: Selector = Selector(title="Purchase Account")
    cost_center: Selector = Selector(title="Cost Center")
    item_grid: Selector = Selector(title="Items")
    import_items: Selector = Selector(title="Print", control_type="Button")
    import_menu_item: Selector = Selector(title="Upload Items from Excel", control_type="MenuItem")
    inventory_window: str = "Inventory List to Upload"
    stock_group: Selector = Selector(auto_id="txtGSGroup")
    paste_from_excel: Selector = Selector(title="Paste from Excel", control_type="Button")
    inventory_grid: Selector = Selector(auto_id="gcStockList")
    inventory_back: Selector = Selector(title="Back", control_type="Button")
    upload_items_menu: Selector = Selector(title="Upload Items", control_type="Button")
    upload_items_to_voucher: Selector = Selector(
        title="Upload Items to VAT Purchase Voucher", control_type="MenuItem"
    )
    attach_pdf: Selector = Selector(title="Attach")
    attach_menu_item: Selector = Selector(title="Attachments", control_type="MenuItem")
    document_viewer: str = "Document Viewer"
    file_dialog: str = "Please select the PDF Document to Attach"
    file_name_field: Selector = Selector(auto_id="1148")
    file_open_button: Selector = Selector(auto_id="1")
    document_close: Selector = Selector(title="Close", control_type="Button")
    save: Selector = Selector(title="Save")
    close: Selector = Selector(title="Close")
    voucher_no: Selector = Selector(title="Voucher No")
    register_search: Selector = Selector(title="Search")
    rollback: Selector = Selector(title="Void")
    date_format: str = "%d-%b-%Y"
    date_format_numeric: str = "%d-%m-%Y"
    date_format_english: str = "%d-%b-%Y"

    @classmethod
    def load(cls, path: str | Path | None) -> "ErpSelectors":
        if not path:
            return cls()
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        values = dict(raw)
        for key in list(values):
            if isinstance(values[key], dict):
                values[key] = Selector(**values[key])
        return cls(**values)

    def to_dict(self) -> dict:
        data = asdict(self)
        return data


def template() -> dict:
    return ErpSelectors().to_dict()

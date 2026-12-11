"""Selectors observed on QuickDice V-5.0.0.3934 (DEMO test company)."""
from __future__ import annotations

from .selectors import ErpSelectors, Selector

WINDOW_TITLE = (
    # ERP 主窗口标题形如「公司名(公司代码) QuickDice ERP Solutions(V-x.x.x.x) - [...]」，
    # 不写死任何公司名，任意账套都能匹配。
    r".+\(\w+\) ?QuickDice ERP Solutions"
)


def observed_selectors(*, verified: bool = False) -> ErpSelectors:
    return ErpSelectors(
        verified=verified,
        version="5.0.0.3934",
        window_title=WINDOW_TITLE,
        new_invoice=Selector(title="Add New VAT Purchase Bill", control_type="Button"),
        supplier=Selector(auto_id="txtSupplierName"),
        invoice_no=Selector(auto_id="txtSupplierBillNo"),
        invoice_date=Selector(auto_id="txtBillDate"),
        supply_date=Selector(auto_id="txtSupplyDate"),
        voucher_date=Selector(auto_id="txtInvoiceDate"),
        effective_date=Selector(auto_id="txtEffectiveDate"),
        due_date=Selector(auto_id="txtDueDate"),
        purchase_account=Selector(auto_id="txtRevenueAccount"),
        cost_center=Selector(auto_id="txtCostCenterCode"),
        item_grid=Selector(auto_id="gcPurchaseChild"),
        save=Selector(title="Save", control_type="Button"),
        close=Selector(title="Close", control_type="Button"),
        voucher_no=Selector(auto_id="txtInvoiceNo"),
        import_menu_item=Selector(title="Upload Items from Excel", control_type="MenuItem"),
        stock_group=Selector(auto_id="txtGSGroup"),
        paste_from_excel=Selector(title="Paste from Excel", control_type="Button"),
        inventory_grid=Selector(auto_id="gcStockList"),
        inventory_back=Selector(title="Back", control_type="Button"),
        upload_items_menu=Selector(title="Upload Items", control_type="Button"),
        upload_items_to_voucher=Selector(title="Upload Items to VAT Purchase Voucher", control_type="MenuItem"),
        attach_menu_item=Selector(title="Attachments", control_type="MenuItem"),
        file_name_field=Selector(auto_id="1148"),
        file_open_button=Selector(auto_id="1"),
        document_close=Selector(title="Close", control_type="Button"),
    )

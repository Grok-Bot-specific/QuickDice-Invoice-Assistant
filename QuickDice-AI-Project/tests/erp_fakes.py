"""Test doubles for the ERP boundary.  No Windows UI or real ERP is touched."""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path

from quickdice.domain import CompanyConfig
from quickdice.erp.adapter import ErpSaveUncertain
from quickdice.erp.models import ErpInvoicePayload, ErpLine, ErpReadback
from quickdice.references import ReferenceBundle, ReferenceRecord


def make_payload(tmp_path: Path, *, company_id: int = 1, code: str = "SKU-1", unit: str = "PCS",
                 review: bool = True, stock_group: str = "Goods", invoice_date: str = "2026-10-04",
                 description: str = "TEST ITEM") -> ErpInvoicePayload:
    root = tmp_path / "invoices"
    root.mkdir(parents=True, exist_ok=True)
    source = root / "invoice.pdf"
    source.write_bytes(b"%PDF-1.4 synthetic invoice")
    import_file = tmp_path / "items.xlsx"
    import_file.write_bytes(b"synthetic workbook")
    config = CompanyConfig(invoice_root=str(root), output_root=str(tmp_path / "output"), target_month="2026-10")
    refs = ReferenceBundle(
        suppliers=[ReferenceRecord("SUP-001", "ACME SUPPLIER", "370000000000003")],
        purchase_accounts=[ReferenceRecord("PUR-001", "GENERAL EXPENSES")],
        cost_centers=[ReferenceRecord("CC-001", "PROJECT A")],
    )
    from quickdice.erp.payload import build_payload
    return build_payload(
        company_id=company_id,
        company_name="TEST COMPANY",
        config=config,
        references=refs,
        source_pdf=source,
        source_sha256=sha256(source.read_bytes()).hexdigest(),
        header={
            "supplier_name": "ACME SUPPLIER",
            "supplier_vat": "370000000000003",
            "invoice_no": "INV-1",
            "invoice_date": invoice_date,
            "supply_date": invoice_date,
            "currency": "SAR",
            "amount_before_tax": "100.00",
            "vat_amount": "15.00",
            "invoice_total": "115.00",
            "purchase_account": "PUR-001",
            "cost_center": "PROJECT A",
        },
        items=[{
            "row": 1,
            "description": description,
            "code": code,
            "code_source": "printed" if code else "absent",
            "unit": unit,
            "quantity": "2",
            "unit_price": "50.00",
            "stock_group": stock_group,
        }],
        review={
            "financial_reviewed": review,
            "reviewer": "TEST REVIEWER" if review else "",
            "confirmed_at": "2026-11-13T00:00:00+00:00" if review else "",
            "fields_confirmed": review,
            "rows_confirmed": review,
        },
        import_file=str(import_file),
    )


class FakeErpAdapter:
    def __init__(self, *, existing: str = "", save_unclear: bool = False,
                 overwrite_code: bool = False, attach_fail: bool = False):
        self.existing = existing
        self.save_unclear = save_unclear
        self.overwrite_code = overwrite_code
        self.attach_fail = attach_fail
        self.connected = False
        self.opened = False
        self.header: dict[str, str] = {}
        self.lines: list[dict[str, str]] = []
        self.voucher = ""
        self.saved = False
        self.attached = False
        self.closed = False
        self.filled = False

    def connect(self, company_name: str) -> None:
        self.connected = True

    def find_existing(self, invoice_key: str) -> str:
        return self.existing

    def open_purchase_form(self) -> None:
        self.opened = True

    def fill_header(self, payload: ErpInvoicePayload) -> None:
        self.filled = True
        self.header = {
            "supplier_account": payload.supplier_account,
            "supplier_name": payload.supplier_name,
            "supplier_vat": payload.supplier_vat,
            "invoice_no": payload.invoice_no,
            "invoice_date": payload.invoice_date.isoformat(),
            "supply_date": payload.supply_date.isoformat(),
            "voucher_date": payload.voucher_date.isoformat(),
            "effective_date": payload.effective_date.isoformat(),
            "due_date": payload.due_date.isoformat(),
            "currency": payload.currency,
            "amount_before_tax": str(payload.amount_before_tax),
            "vat_amount": str(payload.vat_amount),
            "invoice_total": str(payload.invoice_total),
            "purchase_account": payload.purchase_account,
            "cost_center": payload.cost_center,
        }

    def import_items(self, payload: ErpInvoicePayload) -> None:
        self.lines = [line.to_dict() for line in payload.lines]
        if self.overwrite_code:
            self.lines[0]["code"] = "WRONG-CODE"

    def read_back(self) -> ErpReadback:
        return ErpReadback(
            header=dict(self.header),
            lines=tuple(dict(line) for line in self.lines),
            voucher_no=self.voucher,
            attachments=("invoice.pdf",) if self.attached else (),
        )

    def attach_pdf(self, payload: ErpInvoicePayload) -> None:
        if self.attach_fail:
            raise OSError("synthetic attachment failure")
        self.attached = True

    def save(self) -> str:
        if self.save_unclear:
            raise ErpSaveUncertain("synthetic save unclear")
        self.saved = True
        self.voucher = "FAKE-0001"
        return self.voucher

    def close(self, *, save: bool) -> None:
        self.closed = True

    def rollback_test_invoice(self, voucher_no: str) -> None:
        self.voucher = ""


def one_line(code: str = "SKU-1", unit: str = "PCS") -> ErpLine:
    from decimal import Decimal
    return ErpLine(1, "TEST ITEM", code, "printed" if code else "absent", unit,
                   Decimal("2"), Decimal("50.00"), "Goods")

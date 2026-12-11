from hashlib import sha256
import json

from quickdice.domain import CompanyConfig
from quickdice.erp.payload import load_batch_invoice


def test_loader_reads_extraction_and_excel_details_without_faking_review(tmp_path):
    root = tmp_path / "invoices"
    root.mkdir()
    source = root / "invoice.pdf"
    source.write_bytes(b"%PDF-1.4 loader test")
    digest = sha256(source.read_bytes()).hexdigest()
    import_file = tmp_path / "items.xlsx"
    import_file.write_bytes(b"synthetic")
    result = tmp_path / "result.extraction.json"
    result.write_text(json.dumps({
        "original_model_output": {
            "invoice_info": {"supplier_invoice_no": "INV-9", "invoice_date": "04-Oct-2026", "supply_date": "04-Oct-2026"},
            "supplier_info": {"supplier_name": "ACME SUPPLIER", "supplier_vat_number": "370000000000003"},
            "totals": {"amount_before_tax": "100.00", "vat_amount": "15.00", "invoice_total": "115.00"},
            "accounting_suggestions": {"purchase_account": None},
        },
        "candidate": {"company_id": "1", "sha256": digest, "items": []},
    }, ensure_ascii=False), encoding="utf-8")
    index = tmp_path / "latest.json"
    index.write_text(json.dumps({
        "company": "1",
        "files": [{
            "source": str(source), "sha256": digest, "cost_center": "PROJECT A",
            "initial_result": str(result),
            "excel": {"output": str(import_file), "identity": "identity-1", "details": [{
                "row": 1, "code": "SKU-1", "code_source": "printed", "unit": "PCS",
                "quantity": "2", "unit_price": "50.00", "description": "TEST ITEM",
            }]},
        }],
    }), encoding="utf-8")
    config = CompanyConfig(invoice_root=str(root), target_month="2026-10")
    loaded = load_batch_invoice(index_path=index, document_sha=digest, company_id=1,
                                company_name="TEST COMPANY", config=config)
    payload = loaded["payload"]
    assert payload.invoice_no == "INV-9"
    assert payload.lines[0].code == "SKU-1"
    assert payload.import_file == str(import_file)
    assert payload.financial_reviewed is False
    assert payload.review["reviewer"] == ""

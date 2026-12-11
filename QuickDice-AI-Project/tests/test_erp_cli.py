from hashlib import sha256
import json

from quickdice.erp.cli import main
from quickdice.storage import Store


def test_template_command_outputs_unverified_selectors(capsys):
    assert main(["template"]) == 0
    output = capsys.readouterr().out
    assert '"verified": false' in output
    assert '"window_title": "QuickDice"' in output


def test_run_refuses_without_explicit_save_and_test_company():
    assert main(["run", "--company", "1", "--document", "a" * 64]) == 2
    assert main(["run", "--company", "1", "--document", "a" * 64, "--confirm-save"]) == 2


def test_preflight_batch_writes_one_report_per_document(tmp_path, capsys):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    store = Store(data_dir / "quickdice.sqlite3")
    company_id = store.company("TEST COMPANY")
    source = tmp_path / "invoice.pdf"
    source.write_bytes(b"%PDF-1.4 batch test")
    digest = sha256(source.read_bytes()).hexdigest()
    result = tmp_path / "result.extraction.json"
    result.write_text(json.dumps({
        "original_model_output": {
            "invoice_info": {"supplier_invoice_no": "INV-9", "invoice_date": "04-Oct-2026",
                             "supply_date": "04-Oct-2026"},
            "supplier_info": {"supplier_name": "ACME SUPPLIER",
                              "supplier_vat_number": "370000000000003"},
            "totals": {"amount_before_tax": "100.00", "vat_amount": "15.00", "invoice_total": "115.00"},
            "accounting_suggestions": {"purchase_account": None},
        },
        "candidate": {"company_id": str(company_id), "sha256": digest, "items": []},
    }, ensure_ascii=False), encoding="utf-8")
    index = tmp_path / "latest.json"
    index.write_text(json.dumps({
        "company": str(company_id),
        "files": [{
            "source": str(source), "sha256": digest, "initial_result": str(result),
            "excel": {"identity": "identity-1", "details": [{
                "row": 1, "code": "SKU-1", "code_source": "printed", "unit": "PCS",
                "quantity": "2", "unit_price": "50.00", "description": "TEST ITEM",
            }]},
        }],
    }, ensure_ascii=False), encoding="utf-8")
    output = tmp_path / "reports"
    code = main(["--data-dir", str(data_dir), "preflight-batch", "--company", str(company_id),
                 "--index", str(index), "--output-dir", str(output)])
    assert code == 1
    assert len(list(output.glob("*.json"))) == 1
    summary = json.loads(capsys.readouterr().out)
    assert summary[0]["invoice_no"] == "INV-9"
    assert summary[0]["ok"] is False

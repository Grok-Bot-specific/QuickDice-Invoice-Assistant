from datetime import date
import json
from pathlib import Path
from threading import Event
import pytest

from quickdice.automation import LiveErpDisabled
from quickdice.demo import create_demo
from quickdice.dry_run import DryRunService
from quickdice.errors import ErrorCode
from quickdice.recognition import GptApiProvider, LocalPdfReader, LocalModelProvider, UnconfiguredOcr


def prepared(tmp_path, store):
    company, config = create_demo(tmp_path / "demo", store)
    service = DryRunService(store)
    assert service.scan(company, config)["found"] == 3
    return company, config, service


def test_end_to_end_mirror_dates_matches_codes_and_restart(tmp_path, store):
    company, config, service = prepared(tmp_path, store)
    result = service.run(company, config, original_date=date(2026, 9, 15))
    assert result["completed"] == 3 and result["paused"] == 0
    tasks = store.tasks(company)
    all_codes = []
    for task in tasks:
        payload = json.loads(task["result"])
        assert payload["simulated"] and payload["erp_saved"] is False
        assert payload["voucher_number"] is None
        assert payload["cost_center"]["code"] == "DEMO-CC"
        assert payload["supplier"]["code"] == "DEMO-SUP"
        assert payload["purchase_account"]["code"] == "DEMO-PUR"
        assert payload["dates"]["voucher_date"] == "2026-10-01"
        assert payload["dates"]["due_date"] == "2026-09-15"
        assert Path(payload["manifest"]).exists()
        assert Path(payload["excel"]["path"]).is_relative_to(Path(result["output_directory"]) / Path(task["relative_path"]).parent)
        all_codes.extend(row["gscode"] for row in payload["stock"])
    assert all_codes == [f"DEMO{i:04d}" for i in range(1, 7)]
    assert service.scan(company, config)["added"] == 0
    assert service.run(company, config, original_date=date(2026, 9, 15))["completed"] == 0
    assert store.stock_rules(company)[0]["next_offset"] == 6


def test_injected_connection_error_recovers_without_erp(tmp_path, store):
    company, config, service = prepared(tmp_path, store)
    result = service.run(company, config, original_date=date(2026, 9, 15), inject_error=ErrorCode.SQL_CONNECTION)
    assert result["completed"] == 3
    assert sum(task["retries"] for task in store.tasks(company)) == 1
    transitions = [json.loads(event["context"]).get("to") for event in reversed(store.events(company))]
    assert "ERROR" in transitions and "RECOVERING" in transitions and "QUEUED" in transitions


@pytest.mark.parametrize("code", [ErrorCode.SAVE_UNCLEAR, ErrorCode.DUPLICATE_INVOICE, ErrorCode.EXCEL_SLNO])
def test_injected_pause_and_manual_requeue(tmp_path, store, code):
    company, config, service = prepared(tmp_path, store)
    result = service.run(company, config, original_date=date(2026, 9, 15), inject_error=code)
    assert result["completed"] == 2 and result["paused"] == 1
    task = next(t for t in store.tasks(company) if t["status"] == "PAUSED")
    assert service.recover(task["id"], manual=True)
    assert service.run(company, config, original_date=date(2026, 9, 15))["completed"] == 1


def test_stop_leaves_queue_intact(tmp_path, store):
    company, config, service = prepared(tmp_path, store)
    stop = Event()
    def progress(current, total):
        stop.set()
    result = service.run(company, config, original_date=date(2026, 9, 15), stop=stop, progress=progress)
    assert result["completed"] == 1
    assert len([t for t in store.tasks(company) if t["status"] == "QUEUED"]) == 2


def test_export_failure_retains_reservations_for_retry(tmp_path, store):
    company, config, service = prepared(tmp_path, store)
    bad_template = tmp_path / "invalid.xlsx"
    bad_template.write_bytes(b"not an xlsx")
    config.template_path = str(bad_template)
    result = service.run(company, config, original_date=date(2026, 9, 15))
    assert result["paused"] == 3
    assert store.stock_rules(company)[0]["next_offset"] == 6
    for task in store.tasks(company):
        service.recover(task["id"], manual=True)
    config.template_path = ""
    assert service.run(company, config, original_date=date(2026, 9, 15))["completed"] == 3
    assert store.stock_rules(company)[0]["next_offset"] == 6


def test_modified_source_pauses_old_task(tmp_path, store):
    company, config, service = prepared(tmp_path, store)
    task = store.tasks(company)[0]
    Path(task["source"]).write_bytes(b"modified after scan")
    assert service.run(company, config, original_date=date(2026, 9, 15))["paused"] == 1
    assert store.task(task["id"])["status"] == "PAUSED"


def test_local_pdf_text_and_invalid_file(tmp_path, store):
    company, config, service = prepared(tmp_path, store)
    text = LocalPdfReader().extract(Path(store.tasks(company)[0]["source"]))
    assert text.pages == 1 and "SIMULATED" in text.text and not text.needs_ocr
    invalid = tmp_path / "invalid.pdf"
    invalid.write_bytes(b"invalid pdf")
    with pytest.raises(Exception):
        LocalPdfReader().extract(invalid)


def test_live_erp_and_external_ai_are_hard_disabled(tmp_path):
    with pytest.raises(PermissionError):
        LiveErpDisabled().save_invoice({})
    with pytest.raises(PermissionError):
        GptApiProvider().recognize(tmp_path / "invoice.pdf")
    with pytest.raises(NotImplementedError):
        LocalModelProvider().recognize(tmp_path / "invoice.pdf")
    with pytest.raises(NotImplementedError):
        UnconfiguredOcr().extract(tmp_path / "invoice.pdf")

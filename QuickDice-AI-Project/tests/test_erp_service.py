from dataclasses import replace
from pathlib import Path

import pytest

from quickdice.domain import CompanyConfig, StockRule
from quickdice.erp.models import ErpJobStatus, PreflightError
from quickdice.erp.repository import ErpRepository
from quickdice.erp.service import ErpService
from erp_fakes import FakeErpAdapter, make_payload


def service(store, payload) -> ErpService:
    config = CompanyConfig(invoice_root=str(Path(payload.source_pdf).parent), target_month="2026-10")
    return ErpService(store, config)


def test_single_invoice_happy_path(tmp_path, store, company):
    payload = make_payload(tmp_path, company_id=company)
    fake = FakeErpAdapter()
    result = service(store, payload).run(payload, fake, allow_save=True, test_company=True)
    assert result.status == ErpJobStatus.COMPLETE
    assert result.voucher_no == "FAKE-0001"
    assert fake.saved and fake.attached and fake.closed
    assert ErpRepository(store).job(result.job_id)["status"] == "COMPLETE"


def test_second_run_reuses_terminal_job_without_touching_erp(tmp_path, store, company):
    payload = make_payload(tmp_path, company_id=company)
    erp = service(store, payload)
    first = erp.run(payload, FakeErpAdapter(), allow_save=True, test_company=True)
    second_adapter = FakeErpAdapter()
    second = erp.run(payload, second_adapter, allow_save=True, test_company=True)
    assert first.status == second.status == ErpJobStatus.COMPLETE
    assert second_adapter.connected is False


def test_save_requires_both_explicit_flags(tmp_path, store, company):
    payload = make_payload(tmp_path, company_id=company)
    with pytest.raises(PermissionError):
        service(store, payload).run(payload, FakeErpAdapter(), allow_save=False, test_company=True)
    with pytest.raises(PermissionError):
        service(store, payload).run(payload, FakeErpAdapter(), allow_save=True, test_company=False)


def test_existing_invoice_is_duplicate_and_not_saved(tmp_path, store, company):
    payload = make_payload(tmp_path, company_id=company)
    fake = FakeErpAdapter(existing="V-OLD")
    result = service(store, payload).run(payload, fake, allow_save=True, test_company=True)
    assert result.status == ErpJobStatus.DUPLICATE
    assert result.voucher_no == "V-OLD"
    assert fake.saved is False


def test_preflight_blocks_a_new_document_with_the_same_invoice(tmp_path, store, company):
    payload = make_payload(tmp_path, company_id=company)
    erp = service(store, payload)
    first = erp.run(payload, FakeErpAdapter(), allow_save=True, test_company=True)
    assert first.status == ErpJobStatus.COMPLETE
    again = replace(payload, export_identity="other-export")
    adapter = FakeErpAdapter()
    with pytest.raises(PreflightError):
        erp.run(again, adapter, allow_save=True, test_company=True)
    assert adapter.connected is False
    assert adapter.saved is False


def test_save_unclear_is_terminal_and_not_retried(tmp_path, store, company):
    payload = make_payload(tmp_path, company_id=company)
    fake = FakeErpAdapter(save_unclear=True)
    result = service(store, payload).run(payload, fake, allow_save=True, test_company=True)
    assert result.status == ErpJobStatus.SAVE_UNCLEAR
    assert "禁止自动重试" in result.message


def test_code_overwrite_pauses_before_save(tmp_path, store, company):
    payload = make_payload(tmp_path, company_id=company)
    fake = FakeErpAdapter(overwrite_code=True)
    result = service(store, payload).run(payload, fake, allow_save=True, test_company=True)
    assert result.status == ErpJobStatus.PAUSED
    assert any(issue.field == "code" for issue in result.issues)
    assert fake.saved is False


def test_attachment_failure_pauses(tmp_path, store, company):
    payload = make_payload(tmp_path, company_id=company)
    fake = FakeErpAdapter(attach_fail=True)
    result = service(store, payload).run(payload, fake, allow_save=True, test_company=True)
    assert result.status == ErpJobStatus.PAUSED
    assert fake.saved is False


def test_preflight_failure_never_connects(tmp_path, store, company):
    payload = replace(make_payload(tmp_path, company_id=company), currency="")
    fake = FakeErpAdapter()
    with pytest.raises(PreflightError):
        service(store, payload).run(payload, fake, allow_save=True, test_company=True)
    assert fake.connected is False


def test_paused_job_is_not_automatically_reopened(tmp_path, store, company):
    payload = make_payload(tmp_path, company_id=company)
    repo = ErpRepository(store)
    job = repo.create_job(payload)
    repo.pause(job["id"], ErpJobStatus.PREFLIGHT_OK, "synthetic pause")
    fake = FakeErpAdapter()
    result = service(store, payload).run(payload, fake, allow_save=True, test_company=True)
    assert result.status == ErpJobStatus.PAUSED
    assert fake.connected is False


def test_absent_code_uses_the_production_reservation(tmp_path, store, company):
    store.save_stock_rules(company, [StockRule("Goods", True, "", ""), StockRule("Material", False, "Goods", "M-0001")])
    payload = make_payload(tmp_path, company_id=company, code="", stock_group="Material")
    fake = FakeErpAdapter()
    result = service(store, payload).run(payload, fake, allow_save=True, test_company=True)
    assert result.status == ErpJobStatus.COMPLETE
    assert fake.lines[0]["code"] == "M-0001"

from dataclasses import replace

from quickdice.erp.models import ErpJobStatus
from quickdice.erp.repository import ErpRepository
from quickdice.erp.state import transition
from erp_fakes import make_payload


def test_state_machine_accepts_the_happy_path_and_rejects_shortcuts():
    order = [
        ErpJobStatus.DRAFT, ErpJobStatus.PREFLIGHT_OK, ErpJobStatus.FILLED,
        ErpJobStatus.ITEMS_IMPORTED, ErpJobStatus.VERIFIED, ErpJobStatus.ATTACHED,
        ErpJobStatus.SAVED, ErpJobStatus.VOUCHER_VERIFIED, ErpJobStatus.COMPLETE,
    ]
    for current, target in zip(order, order[1:]):
        assert transition(current, target) is target
    try:
        transition(ErpJobStatus.DRAFT, ErpJobStatus.SAVED)
    except ValueError:
        pass
    else:
        raise AssertionError("shortcut transition must fail")


def test_pause_can_only_resume_to_explicit_step():
    assert transition(ErpJobStatus.PAUSED, ErpJobStatus.VERIFIED, resume_from="VERIFIED") is ErpJobStatus.VERIFIED
    try:
        transition(ErpJobStatus.PAUSED, ErpJobStatus.COMPLETE, resume_from="VERIFIED")
    except ValueError:
        pass
    else:
        raise AssertionError("paused job must not jump to complete")


def test_repository_is_idempotent_and_records_voucher(tmp_path, store):
    payload = make_payload(tmp_path)
    repo = ErpRepository(store)
    first = repo.create_job(payload)
    second = repo.create_job(payload)
    assert first["id"] == second["id"]
    repo.update_status(first["id"], ErpJobStatus.COMPLETE, voucher_no="V-001")
    assert repo.job(first["id"])["status"] == "COMPLETE"
    repo.record_voucher(payload.company_id, "V-001", payload.invoice_key(), payload.source_sha256)
    assert repo.voucher_exists(payload.company_id, payload.invoice_key())
    assert repo.list_jobs(payload.company_id)[0]["id"] == first["id"]
    duplicate = repo.create_job(replace(payload, export_identity="another-version"))
    assert duplicate["id"] == first["id"]


def test_repository_creates_separate_tables(tmp_path, store):
    ErpRepository(store).ensure_schema()
    with store.connection() as db:
        names = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"erp_jobs", "erp_vouchers", "erp_events", "erp_artifacts"} <= names

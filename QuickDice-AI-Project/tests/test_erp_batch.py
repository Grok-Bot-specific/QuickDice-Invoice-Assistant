from dataclasses import replace

from erp_fakes import FakeErpAdapter, make_payload
from quickdice.domain import CompanyConfig
from quickdice.erp.batch import run_batch
from quickdice.erp.service import ErpService


def _service(store, payload):
    return ErpService(store, CompanyConfig(target_month="2026-10"))


def _payloads(tmp_path, count):
    base = make_payload(tmp_path)
    return [
        replace(base, invoice_no=f"INV-{index}", export_identity=f"export-{index}")
        for index in range(1, count + 1)
    ]


def test_batch_processes_every_invoice(tmp_path, store, company):
    payloads = _payloads(tmp_path, 3)
    outcomes = run_batch(payloads, _service(store, payloads[0]), FakeErpAdapter,
                         allow_save=True)
    assert [item.status for item in outcomes] == ["COMPLETE", "COMPLETE", "COMPLETE"]
    assert all(item.voucher_no for item in outcomes)


def test_paused_invoice_stops_the_queue(tmp_path, store, company):
    payloads = _payloads(tmp_path, 3)
    calls = {"count": 0}

    def factory():
        calls["count"] += 1
        return FakeErpAdapter(attach_fail=(calls["count"] == 2))

    outcomes = run_batch(payloads, _service(store, payloads[0]), factory, allow_save=True)
    assert [item.status for item in outcomes] == ["COMPLETE", "PAUSED"]
    assert calls["count"] == 2


def test_preflight_failure_is_isolated(tmp_path, store, company):
    payloads = _payloads(tmp_path, 3)
    payloads[1] = replace(payloads[1], currency="")
    outcomes = run_batch(payloads, _service(store, payloads[0]), FakeErpAdapter,
                         allow_save=True)
    assert [item.status for item in outcomes] == ["COMPLETE", "PREFLIGHT_FAILED", "COMPLETE"]

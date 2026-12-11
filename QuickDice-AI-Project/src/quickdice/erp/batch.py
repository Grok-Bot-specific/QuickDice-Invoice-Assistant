"""Sequential ERP queue with per-invoice failure isolation.

A voucher that needs a human decision (paused, duplicate, unclear save) stops
the queue; any other failure is recorded and the next invoice continues.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable

from .adapter import ErpAdapter
from .models import ErpInvoicePayload, PreflightError
from .service import ErpService

STOP_STATUSES = {"PAUSED", "DUPLICATE", "SAVE_UNCLEAR"}


@dataclass(frozen=True)
class BatchOutcome:
    invoice_no: str
    status: str
    voucher_no: str = ""
    message: str = ""

    def to_dict(self) -> dict:
        return {
            "invoice_no": self.invoice_no,
            "status": self.status,
            "voucher_no": self.voucher_no,
            "message": self.message,
        }


def run_batch(
    payloads: Iterable[ErpInvoicePayload],
    service: ErpService,
    adapter_factory: Callable[[], ErpAdapter],
    *,
    allow_save: bool,
    actor: str = "",
) -> list[BatchOutcome]:
    outcomes: list[BatchOutcome] = []
    for payload in payloads:
        try:
            result = service.run(
                payload, adapter_factory(), allow_save=allow_save, test_company=True, actor=actor
            )
        except PreflightError as exc:
            outcomes.append(BatchOutcome(payload.invoice_no, "PREFLIGHT_FAILED", message=str(exc)))
            continue
        outcomes.append(
            BatchOutcome(payload.invoice_no, result.status, result.voucher_no, result.message)
        )
        if result.status in STOP_STATUSES:
            break
    return outcomes

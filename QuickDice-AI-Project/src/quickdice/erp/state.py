"""Explicit ERP job transitions; no implicit retry of uncertain saves."""
from __future__ import annotations

from .models import ErpJobStatus


ACTIVE = {
    ErpJobStatus.DRAFT,
    ErpJobStatus.PREFLIGHT_OK,
    ErpJobStatus.FILLED,
    ErpJobStatus.ITEMS_IMPORTED,
    ErpJobStatus.VERIFIED,
    ErpJobStatus.ATTACHED,
    ErpJobStatus.SAVED,
    ErpJobStatus.VOUCHER_VERIFIED,
}

TRANSITIONS: dict[ErpJobStatus, set[ErpJobStatus]] = {
    ErpJobStatus.DRAFT: {ErpJobStatus.PREFLIGHT_OK, ErpJobStatus.PAUSED},
    ErpJobStatus.PREFLIGHT_OK: {ErpJobStatus.FILLED, ErpJobStatus.PAUSED},
    ErpJobStatus.FILLED: {ErpJobStatus.ITEMS_IMPORTED, ErpJobStatus.PAUSED},
    ErpJobStatus.ITEMS_IMPORTED: {ErpJobStatus.VERIFIED, ErpJobStatus.PAUSED},
    ErpJobStatus.VERIFIED: {ErpJobStatus.ATTACHED, ErpJobStatus.SAVED, ErpJobStatus.PAUSED},
    ErpJobStatus.ATTACHED: {ErpJobStatus.SAVED, ErpJobStatus.PAUSED},
    ErpJobStatus.SAVED: {ErpJobStatus.VOUCHER_VERIFIED, ErpJobStatus.SAVE_UNCLEAR, ErpJobStatus.PAUSED},
    ErpJobStatus.VOUCHER_VERIFIED: {ErpJobStatus.COMPLETE, ErpJobStatus.PAUSED},
    ErpJobStatus.COMPLETE: set(),
    ErpJobStatus.PAUSED: set(ACTIVE),
    ErpJobStatus.DUPLICATE: set(),
    ErpJobStatus.SAVE_UNCLEAR: set(),
}


def transition(current: ErpJobStatus | str, target: ErpJobStatus | str, *, resume_from: str | None = None) -> ErpJobStatus:
    current_status = ErpJobStatus(str(current))
    target_status = ErpJobStatus(str(target))
    if current_status is ErpJobStatus.PAUSED:
        if not resume_from:
            raise ValueError("从 PAUSED 继续时必须指定 resume_from")
        if target_status is not ErpJobStatus(resume_from):
            raise ValueError(f"暂停任务只能恢复到 {resume_from}，不能直接到 {target_status}")
        return target_status
    if target_status not in TRANSITIONS[current_status]:
        raise ValueError(f"不允许从 {current_status} 转到 {target_status}")
    return target_status


def require_terminal(status: ErpJobStatus | str) -> bool:
    return ErpJobStatus(str(status)) in {ErpJobStatus.COMPLETE, ErpJobStatus.DUPLICATE, ErpJobStatus.SAVE_UNCLEAR}

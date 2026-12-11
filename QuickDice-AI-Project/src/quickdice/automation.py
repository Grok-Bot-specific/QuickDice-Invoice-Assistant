"""Live ERP capability is deliberately absent in phase 1."""
from typing import Protocol


class ErpAdapter(Protocol):
    def save_invoice(self, payload: dict) -> str: ...


class LiveErpDisabled:
    def save_invoice(self, payload: dict) -> str:
        raise PermissionError("第一阶段禁用真实 ERP 写入、保存、Verify、Approve 和 Post to Ledgers")

"""Apply the 发票编码 switches: disabled groups are replaced, printed codes win."""
from __future__ import annotations

from dataclasses import replace

from ..export_codes import reserve
from .models import ErpInvoicePayload


def apply_stock_rules(store, payload: ErpInvoicePayload) -> ErpInvoicePayload:
    rules = {row["name"]: row for row in store.stock_rules(payload.company_id)}
    lines = list(payload.lines)
    targets: dict[str, list[int]] = {}
    for index, line in enumerate(lines):
        rule = rules.get(line.stock_group)
        if not rule or rule["enabled"] or not rule["replacement"]:
            continue
        # The original group cannot be selected in ERP, so the replacement wins.
        lines[index] = replace(line, stock_group=rule["replacement"])
        if not line.code.strip() or line.code_source == "absent":
            lines[index] = replace(lines[index], code="", code_source="absent")
            targets.setdefault(line.stock_group, []).append(index)
    if not targets:
        return replace(payload, lines=tuple(lines))
    for group, indexes in targets.items():
        candidate = {"items": [line.to_dict() for line in lines]}
        details = [{"row": line.row, "code_source": line.code_source} for line in lines]
        assigned = reserve(store, payload.company_id, payload.source_sha256, candidate, details, group)
        for index in indexes:
            if lines[index].row in assigned:
                lines[index] = replace(lines[index], code=assigned[lines[index].row], code_source="generated")
    return replace(payload, lines=tuple(lines))

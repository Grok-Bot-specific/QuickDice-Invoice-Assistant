"""CLI 与桌面端共享数据存储（prepared-expected.json / inspect-results.json）。

CLI 跑通的数据写入这里后，桌面版启动即可直接加载展示与续跑。
"""
from __future__ import annotations

from dataclasses import asdict
import json
from pathlib import Path
from typing import Any

from .models import (
    CheckItem,
    CheckStatus,
    InspectResult,
    InvoiceExpected,
    LineItemData,
    SupplierDetailsData,
)
from .paths import atomic_write_text


def expected_store_path(output_dir: Path | str) -> Path:
    return Path(output_dir) / "prepared-expected.json"


def results_store_path(output_dir: Path | str) -> Path:
    return Path(output_dir) / "inspect-results.json"


def save_expected_list(items: list[InvoiceExpected], output_dir: Path | str) -> Path:
    path = expected_store_path(output_dir)
    payload = [asdict(item) for item in items]
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2))
    return path


def load_expected_list(output_dir: Path | str) -> list[InvoiceExpected]:
    path = expected_store_path(output_dir)
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(raw, list):
        return []
    items: list[InvoiceExpected] = []
    for d in raw:
        if not isinstance(d, dict):
            continue
        sd_raw = d.get("supplier_details") or {}
        sd = SupplierDetailsData(**{k: v for k, v in sd_raw.items() if k in SupplierDetailsData.__dataclass_fields__})
        lines = [
            LineItemData(**{k: v for k, v in ln.items() if k in LineItemData.__dataclass_fields__})
            for ln in (d.get("lines") or [])
            if isinstance(ln, dict)
        ]
        fields = {k: v for k, v in d.items() if k in InvoiceExpected.__dataclass_fields__ and k not in ("supplier_details", "lines")}
        items.append(InvoiceExpected(**fields, supplier_details=sd, lines=lines))
    return items


def save_results_map(results: dict[str, InspectResult], output_dir: Path | str) -> Path:
    path = results_store_path(output_dir)
    payload = {k: v.to_dict() for k, v in results.items()}
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2))
    return path


def load_results_map(output_dir: Path | str) -> dict[str, InspectResult]:
    path = results_store_path(output_dir)
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, InspectResult] = {}
    status_by_val = {s.value: s for s in CheckStatus}
    for k, d in raw.items():
        if not isinstance(d, dict):
            continue
        checks = []
        for c in d.get("checks") or []:
            if not isinstance(c, dict):
                continue
            st = status_by_val.get(str(c.get("status") or ""), CheckStatus.MISMATCH)
            checks.append(
                CheckItem(
                    key=str(c.get("key") or ""),
                    label=str(c.get("label") or ""),
                    expected=str(c.get("expected") or ""),
                    actual=str(c.get("actual") or ""),
                    status=st,
                    detail=str(c.get("detail") or ""),
                    fixable=bool(c.get("fixable")),
                    fixed_value=str(c.get("fixed_value") or ""),
                )
            )
        fields = {k2: v2 for k2, v2 in d.items() if k2 in InspectResult.__dataclass_fields__ and k2 != "checks"}
        out[k] = InspectResult(**fields, checks=checks)
    return out

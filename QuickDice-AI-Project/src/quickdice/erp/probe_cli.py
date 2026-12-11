"""Standalone probe used by the in-app ERP panel (win32 backend)."""
from __future__ import annotations

import json

from . import win32_adapter as w


def main() -> int:
    rows = []
    try:
        form = w.find_form()
        if form is None:
            rows.append({"name": "window", "status": "missing", "detail": "未找到 VAT Purchase Edit Form"})
        else:
            w.ensure_visible(form)
            for field in w.read_fields_visible(form, w.HEADER_FIELDS):
                rows.append({"name": field.name, "status": field.status, "detail": field.value})
            details = w.read_fields_visible(form, w.DETAIL_FIELDS)
            on_other = any(
                r.status == "ok" and r.value and not r.value.startswith("PUR-")
                and r.value.lower() not in {"14-nov-2026"}
                for r in details
                if r.name == "cost_center"
            )
            for field in details:
                if on_other:
                    rows.append({"name": field.name, "status": field.status, "detail": field.value})
                else:
                    rows.append({
                        "name": field.name,
                        "status": "page",
                        "detail": "请切到 Other Details 页再检测",
                    })
    except Exception as exc:
        rows.append({"name": "probe", "status": "error", "detail": str(exc)})
    print(json.dumps(rows, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


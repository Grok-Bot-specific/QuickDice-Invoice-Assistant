"""独立进程读取 ERP 表单明细（UIA 在 ERP 高负载时会卡死，必须能被打断）。

由 erp_entry.read_form_lines() 以子进程方式调用，超时直接 kill，不影响主流程。
用法：python scripts/erp_lines_probe.py <form_hwnd>
输出：一行 JSON，形如 {"rows":[{"code":..,"description":..}],"scope":"table","seconds":1.2}

2026-11-19 实测：直接对整表单 descendants(DataItem) 在远程 ERP 上会跑 35s+ 还不返回。
改成先定位明细网格容器（Table），只在该容器内查行，范围小一到两个数量级。
"""
from __future__ import annotations

import ctypes
import json
import re
import sys
import time


def main() -> int:
    if len(sys.argv) < 2:
        print("{}")
        return 2
    hwnd = int(sys.argv[1])
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    from pywinauto.uia_element_info import UIAElementInfo
    from pywinauto.controls.uiawrapper import UIAWrapper

    started = time.time()
    wrapper = UIAWrapper(UIAElementInfo(hwnd))

    def collect(candidates):
        found = []
        for row in candidates:
            if not re.match(r"Row \d+$", (row.element_info.name or "").strip()):
                continue
            record: dict[str, str] = {}
            for cell in row.children():
                name = (cell.element_info.name or "")
                key = name.split(" row ")[0].strip()
                # 只取两列：Item Code 与 Description。其余列（Qty/Price/Unit）
                # 每次读取都是一趟 UIA 往返，在远程 ERP 上代价很高，核对也用不到。
                if not (key.startswith("Item Code") or key.startswith("Description")):
                    continue
                try:
                    value = cell.legacy_properties().get("Value", "")
                except Exception:
                    continue
                if key.startswith("Item Code"):
                    record["code"] = value
                else:
                    record["description"] = value
            found.append(record)
        return found

    rows: list[dict[str, str]] = []
    scope = "none"

    # 1) 先找明细网格容器：容器内的行数远小于整表单，能少跑大量跨网络 RPC
    try:
        tables = wrapper.descendants(control_type="Table")
    except Exception:
        tables = []
    for table in tables:
        try:
            got = collect(table.descendants(control_type="DataItem"))
        except Exception:
            continue
        if got:
            rows = got
            scope = "table"
            break

    # 2) 没有 Table 或表里没读到，退回整表单按 DataItem 过滤
    if not rows:
        try:
            rows = collect(wrapper.descendants(control_type="DataItem"))
            scope = "form"
        except Exception:
            rows = []

    # 3) 某些皮肤不暴露 DataItem，最后退回整树
    if not rows:
        try:
            rows = collect(wrapper.descendants())
            scope = "tree"
        except Exception:
            rows = []

    print(json.dumps({
        "rows": rows,
        "scope": scope,
        "tables": len(tables),
        "seconds": round(time.time() - started, 1),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""S0 探针：摸清 QuickDice 的 Save / Update / Save & Close 三种点击的真实语义。

只读优先。默认只做快照，不做任何点击；真点必须显式 --confirm。
只允许三个白名单按钮：save / update / save-close。
Verify、Approve、Post to Ledgers 永久禁止（会计动作，不得自动化）。

用法：
    python scripts/probe_save_semantics.py snapshot
    python scripts/probe_save_semantics.py click --button save --confirm --case 4596
    python scripts/probe_save_semantics.py record --case 4596 --registered yes --note "3 秒后出现"

产出：docs/phase3/probe/<case>-<step>-<时间戳>.json 与同名 .png
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "phase3" / "probe"

ERP_HINTS = (
    "vat purchase",
    "quickdice",
    "inventory list to upload",
    "document viewer",
    "ledger account",
)

FORBIDDEN = ("post to ledgers", "approve", "verify")

# 底部工具栏按钮中心相对客户区的比例。窗口最大化、1920x1030 客户区实测。
BUTTONS = {
    "save": (0.0604, 0.9573),
    "update": (0.0604, 0.9573),   # 导入商品后首按钮由 Save 变 Update，位置相同
    "save-close": (0.1219, 0.9573),
}


def desktop():
    try:
        from pywinauto import Desktop
    except ImportError:
        sys.exit("需要 pywinauto：pip install -r requirements-erp.txt")
    return Desktop(backend="win32")


def erp_windows():
    found = []
    for win in desktop().windows():
        try:
            title = win.window_text()
            klass = win.class_name()
        except Exception:
            continue
        if klass == "#32770":
            continue
        # QuickDice 是 WinForms 程序；按类名收窄，避免把浏览器标题里的 "quickdice" 也算进来。
        if not klass.startswith("WindowsForms10"):
            continue
        if not any(hint in title.lower() for hint in ERP_HINTS):
            continue
        found.append((win, title, klass))
    return found


def dialogs():
    boxes = []
    for win in desktop().windows():
        try:
            if win.class_name() != "#32770":
                continue
        except Exception:
            continue
        boxes.append(win)
    return boxes


def dialog_text(box) -> list[str]:
    texts = []
    for child in box.descendants():
        try:
            if child.class_name() in ("Static", "Edit") and child.window_text():
                texts.append(child.window_text().strip())
        except Exception:
            continue
    return [t for t in texts if t]


def geometry(win) -> dict:
    try:
        rect = win.client_rect()
        return {
            "client": [rect.left, rect.top, rect.right, rect.bottom],
            "width": rect.right - rect.left,
            "height": rect.bottom - rect.top,
        }
    except Exception as exc:
        return {"error": str(exc)}


def edit_count(win) -> int:
    count = 0
    for child in win.descendants():
        try:
            if child.class_name().startswith("WindowsForms10.EDIT"):
                count += 1
        except Exception:
            continue
    return count


def snapshot() -> dict:
    windows = []
    for win, title, klass in erp_windows():
        windows.append({
            "title": title,
            "class": klass,
            "edits": edit_count(win),
            **geometry(win),
        })
    boxes = [{"text": dialog_text(box)} for box in dialogs()]
    return {
        "taken_at": datetime.now().isoformat(timespec="seconds"),
        "windows": windows,
        "dialogs": boxes,
    }


def screenshot(tag: str) -> str:
    try:
        from PIL import ImageGrab
    except ImportError:
        return ""
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"{tag}.png"
    try:
        ImageGrab.grab().save(path)
        return str(path)
    except Exception:
        return ""


def save_json(tag: str, data: dict) -> Path:
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"{tag}.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def click_button(button: str, case: str, confirm: bool, xy: str) -> int:
    if button not in BUTTONS:
        sys.exit(f"不支持的按钮：{button}；只允许 {sorted(BUTTONS)}")
    if any(word in button.lower() for word in FORBIDDEN):
        sys.exit("该按钮属于会计动作，永久禁止自动化")

    targets = [(win, title) for win, title, _ in erp_windows() if "vat purchase edit form" in title.lower()]
    if not targets:
        sys.exit("没有找到 VAT Purchase Edit Form；请先在 ERP 里打开一张待保存的测试票")

    win, title = targets[0]
    rect = win.client_rect()
    if xy:
        x, y = (int(v) for v in xy.split(","))
    else:
        rx, ry = BUTTONS[button]
        x = rect.left + int((rect.right - rect.left) * rx)
        y = rect.top + int((rect.bottom - rect.top) * ry)

    tag = f"{case}-{button}-{datetime.now():%Y%m%d-%H%M%S}"
    before = snapshot()
    print(f"窗口     : {title}")
    print(f"点击目标 : {button} -> 屏幕坐标 ({x}, {y})")

    if not confirm:
        print("未加 --confirm，只做预演，不点击。")
        save_json(tag, {"mode": "dry-run", "button": button, "xy": [x, y], "before": before})
        return 0

    shot_before = screenshot(f"{tag}-before")
    before_dialogs = {tuple(sorted(d["text"])) for d in before["dialogs"]}

    try:
        win.set_focus()
    except Exception as exc:
        print(f"[warn] 聚焦失败：{exc}")
    time.sleep(0.4)

    import ctypes
    user32 = ctypes.windll.user32
    user32.SetCursorPos(x, y)
    time.sleep(0.25)
    user32.mouse_event(0x0002, 0, 0, 0, 0)
    time.sleep(0.06)
    user32.mouse_event(0x0004, 0, 0, 0, 0)

    observed = []
    deadline = time.time() + 8.0
    while time.time() < deadline:
        time.sleep(0.25)
        current = snapshot()
        fresh = [d["text"] for d in current["dialogs"] if tuple(sorted(d["text"])) not in before_dialogs]
        if fresh:
            observed.extend(fresh)
            break

    still_open = any("vat purchase edit form" in title.lower() for _, title, _ in erp_windows())
    after = snapshot()
    shot_after = screenshot(f"{tag}-after")

    result = {
        "mode": "click",
        "button": button,
        "xy": [x, y],
        "clicked_at": datetime.now().isoformat(timespec="seconds"),
        "form_still_open": still_open,
        "new_dialogs": observed,
        "before": before,
        "after": after,
        "screenshots": [p for p in (shot_before, shot_after) if p],
    }
    path = save_json(tag, result)

    print(f"表单仍在 : {still_open}")
    print(f"新弹窗   : {observed or '（8 秒内没有捕获到新弹窗）'}")
    print(f"记录     : {path}")
    print()
    print("下一步：手动打开 Register，按本次 Voucher Date 所在月份检索，确认该票是否出现，然后执行")
    print(f"  python scripts/probe_save_semantics.py record --case {case} --registered yes|no|error --note '...'")
    return 0


def record(case: str, registered: str, note: str, voucher_no: str) -> int:
    if registered not in ("yes", "no", "error"):
        sys.exit("--registered 只能是 yes / no / error")
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"{case}-facts.jsonl"
    row = {
        "recorded_at": datetime.now().isoformat(timespec="seconds"),
        "case": case,
        "voucher_no": voucher_no,
        "registered": registered,
        "note": note,
    }
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"已追加事实行：{path}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="QuickDice Save 语义探针（只读优先）")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_snap = sub.add_parser("snapshot", help="只读快照：窗口、客户区、EDIT 数量、弹窗")
    p_snap.add_argument("--case", default="snapshot")

    p_click = sub.add_parser("click", help="点击白名单按钮并记录弹窗与表单状态")
    p_click.add_argument("--button", required=True, choices=sorted(BUTTONS))
    p_click.add_argument("--case", required=True)
    p_click.add_argument("--confirm", action="store_true", help="不加则只预演不点击")
    p_click.add_argument("--xy", default="", help="覆盖坐标，格式 x,y")

    p_rec = sub.add_parser("record", help="登记 Register 观察结果")
    p_rec.add_argument("--case", required=True)
    p_rec.add_argument("--registered", required=True, choices=["yes", "no", "error"])
    p_rec.add_argument("--note", default="")
    p_rec.add_argument("--voucher-no", default="")

    args = parser.parse_args()
    if args.cmd == "snapshot":
        data = snapshot()
        path = save_json(f"{args.case}-{datetime.now():%Y%m%d-%H%M%S}", data)
        print(json.dumps(data, ensure_ascii=False, indent=2))
        print(f"\n记录：{path}")
        return 0
    if args.cmd == "click":
        return click_button(args.button, args.case, args.confirm, args.xy)
    return record(args.case, args.registered, args.note, args.voucher_no)


if __name__ == "__main__":
    raise SystemExit(main())

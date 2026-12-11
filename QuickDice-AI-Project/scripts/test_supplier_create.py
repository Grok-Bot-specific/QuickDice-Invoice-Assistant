# -*- coding: utf-8 -*-
"""独立测试：新供应商建档填充（**绝不保存**，不产生任何 ERP 数据）。

用途
    验证 Supplier Code 右侧「+」新建 Ledger Account 的字段填充是否准确。
    唯一的新供应商素材只有一张，不能真录，所以这里只填 + 回读校验 + 关闭。

用法
    python scripts/test_supplier_create.py --invoice 164
    python scripts/test_supplier_create.py --invoice 164 --keep-open   # 填完不关，留给人看

前置
    1. 该票已识别，且 output/ERP-ENTRY-DATA.json 里有它
    2. ERP 已打开并停在 VAT Purchase Register
    3. 屏幕 1920×1080 / DPI 125%

流程
    Register → Add New → 点 Supplier Code 右侧 + → 填 18 个字段
    → Other ID Type（票面有才填）→ Country Code（逐字符 s,a）
    → 逐字段回读比对 → 截图 → Close（不保存）→ Back 放弃表单
"""
import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import erp_entry as E  # noqa: E402
import keys  # noqa: E402

DATA = ROOT / "output" / "ERP-ENTRY-DATA.json"
SHOT_DIR = ROOT / "data" / "logs"


def load_entry(needle: str) -> dict:
    rows = json.loads(DATA.read_text(encoding="utf-8"))
    for no, entry in rows.items():
        if needle in str(no):
            return entry
    raise SystemExit(f"ERP-ENTRY-DATA.json 里找不到 {needle}")


def screenshot(tag: str) -> Path:
    from PIL import ImageGrab
    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    path = SHOT_DIR / f"supplier-test-{tag}-{time.strftime('%H%M%S')}.png"
    ImageGrab.grab().save(path)
    print(f"[shot] {path}")
    return path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--invoice", required=True)
    ap.add_argument("--keep-open", action="store_true", help="填完不关闭窗口")
    args = ap.parse_args()

    entry = load_entry(args.invoice)
    name = (entry.get("supplier_name") or "").strip()
    vat = (entry.get("supplier_vat") or "").strip()
    details = entry.get("supplier_details") or {}
    print(f"票号 {entry.get('invoice_no')} | 名称 {name!r} | VAT {vat!r}")
    print(f"地址字段 {len(details)} 项: {sorted(details)[:6]}…")

    # ---- 1. 打开新票 ----
    reg = E.find("VAT Purchase Register")
    if reg is None:
        print("[fail] ERP 不在 VAT Purchase Register")
        return 2
    E.activate(reg, maximize=True)
    time.sleep(1.0)
    E.click(950, 957, 1.0)
    form = None
    for _ in range(90):
        form = E.find("VAT Purchase Edit Form")
        if form is not None:
            break
        time.sleep(1.0)
    if form is None:
        print("[fail] Edit Form 没打开")
        return 3
    E.activate(form, maximize=True)
    time.sleep(6.0)
    print("[ok] 新票已打开")

    # ---- 2. 点 Supplier Code 右侧 + ----
    E.click(794, 110, 2.0)
    win = E.wait_for("Ledger Account", 40)
    if win is None:
        print("[fail] Ledger Account 没打开")
        return 4
    E.activate(win)
    for _ in range(20):
        if sum(1 for c in win.descendants() if "EDIT" in c.class_name().upper()) >= 8:
            break
        time.sleep(1.0)
    print("[ok] 新建供应商窗口已打开")
    screenshot("open")

    # ---- 3. 填字段（与 create_supplier 同一套 plan，唯一区别是不 Save）----
    is_arabic = bool(E.re.search(r"[\u0600-\u06FF]", name))
    en_value = details.get("supplier_name_en") or ("" if is_arabic else name)
    ar_value = details.get("supplier_name_arabic") or (name if is_arabic else "")
    coords = {key: xy for xy, key, _label in E.LEDGER_FIELDS}
    plan = [
        ("account_head_name", en_value or ar_value, "Account Head Name (EN)"),
        ("account_head_arabic", ar_value or en_value, "Account Head (Arabic)"),
        ("supplier_name_en", en_value or ar_value, "Supplier Name (EN)"),
        ("supplier_name_arabic", ar_value or en_value, "Supplier Name (Arabic)"),
        ("supplier_vat", vat, "Supplier VAT"),
        ("street_name", details.get("street_name", ""), "Address - Street Name"),
        ("street_name_arabic", details.get("street_name_arabic", ""), "Address Street (Arabic)"),
        ("additional_address", details.get("additional_address", ""), "Address - Additional Address"),
        ("additional_address_arabic", details.get("additional_address_arabic", ""), "Additional Address (Arabic)"),
        ("building_number", details.get("building_number", ""), "Building Number"),
        ("client_city", details.get("client_city", ""), "Client City"),
        ("client_city_arabic", details.get("client_city_arabic", ""), "Client City (Arabic)"),
        ("additional_number", details.get("additional_number", ""), "Additional Number"),
        ("province_state", details.get("province_state", ""), "Province / State"),
        ("province_arabic", details.get("province_arabic", ""), "Province (Arabic)"),
        ("postal_code", details.get("postal_code", ""), "Postal Code"),
        ("district_neighborhood", details.get("district_neighborhood", ""), "District / Neighborhood"),
        ("neighborhood_arabic", details.get("neighborhood_arabic", ""), "Neighborhood (Arabic)"),
    ]

    filled = {}
    for key, value, label in plan:
        if not str(value or "").strip():
            print(f"  [skip] {label}: 票面为空")
            continue
        x, y = coords[key]
        try:
            E.fill_simple(win, x, y, str(value), label)
            filled[key] = str(value)
        except Exception as exc:
            print(f"  [fail] {label}: {type(exc).__name__}: {exc}")

    # ---- 4. Other ID Type + Country Code ----
    if details.get("supplier_other_id"):
        keys.click(1175, 544, 1.6)
        time.sleep(0.5)
        keys.tap("c", 0.5)
        keys.tap("enter", 0.8)
        keys.tap("right", 0.4)
        E.paste(details["supplier_other_id"])
        keys.chord("ctrl", "v", pause=0.15)
        time.sleep(0.4)
        filled["supplier_other_id"] = details["supplier_other_id"]
        print(f"  [ok] Other ID Type <- Commercial Registration / {details['supplier_other_id']}")

    keys.click(1362, 812, 0.5)
    time.sleep(0.5)
    keys.tap("s", 0.5)
    keys.tap("a", 0.5)
    time.sleep(0.5)
    keys.tap("enter", 0.8)
    time.sleep(0.8)
    print("  [ok] Country Code <- Saudi Arabia")

    screenshot("filled")

    # ---- 5. 回读校验 ----
    got = E.read_ledger_values(win)
    print("\n=== 回读校验 ===")
    bad = []
    for key, value, label in plan:
        want = (value or "").strip()
        if not want:
            continue
        actual = (got.get(key) or "").strip()
        head = want[:18]
        ok = head and head in actual
        mark = "OK  " if ok else "DIFF"
        print(f"  [{mark}] {label}: 期望 {want[:34]!r} / 实际 {actual[:34]!r}")
        if not ok:
            bad.append((label, want, actual))
    if "supplier_other_id" in filled:
        print(f"  [OK  ] Supplier Other ID: {filled['supplier_other_id']}（下拉值无法按坐标回读，靠人工看图）")

    print(f"\n结论：{len(plan) - len(bad)} 项通过，{len(bad)} 项不符")

    # ---- 6. 关闭，不保存 ----
    if args.keep_open:
        print("\n[hold] --keep-open：窗口保留，人工核对后自己关")
        return 0

    E._click_ledger_button(win, "Close")
    time.sleep(1.5)
    E.drain_dialogs("关闭供应商")
    if E.find("Ledger Account") is not None:
        print("[warn] Ledger Account 没关掉，发送 Esc")
        keys.tap("esc", 1.0)
        E.drain_dialogs("Esc 关闭")

    form = E.find("VAT Purchase Edit Form")
    if form is not None:
        E.activate(form, maximize=True)
        E.click(675, 994, 2.0)
        E.drain_dialogs("放弃表单")
        print("[ok] 表单已放弃")
    print("[done] 全程未保存，ERP 无新增数据")
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())

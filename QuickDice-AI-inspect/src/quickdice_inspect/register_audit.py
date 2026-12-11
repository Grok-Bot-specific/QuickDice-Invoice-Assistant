"""VAT Purchase Register 滚屏全量三金额快查（Amount Before Tax / Total VAT Amount / Bill Amount）。

功能：
1. 不逐张打开凭证：直接在 VAT Purchase Register 列表区通过鼠标滚轮滚动 + 本地 RapidOCR
   读出全部 ~696 张凭证的 (PurchaseVoucherNo, Amount Before Tax, Total VAT Amount, Bill Amount)，
   每行做数学自校验（Amount + VAT == Bill Amount）。
2. 递归扫描 10 月份文件夹内所有 600+ PDF：
   - 优先命中本地 pdf-cache / ERP-ENTRY-DATA 缓存；
   - 其次用免费 ZATCA 二维码校验（若与 ERP 三金额全一致则秒过，不花 AI 费用）；
   - 无二维码或与 ERP 相差 >= 0.001（0.1 分）时，调视觉 AI 精读原发票 PDF 确认票面三金额并缓存。
3. 把相差 >= 0.001（0.1 分）的差异票 + Register 未找到的票导出到桌面 Excel。
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
import time
from typing import Any, Callable

from .ai_reader import recognize_invoice_pdf
from .bridge import QuickDiceBridge
from .config import InspectConfig
from .erp_locator import REGISTER_COORDS, _find_filter_row_y, _scroll_at
from .expected import scan_invoice_pdfs, sha256_file
from .network_guard import (
    dismiss_erp_popups,
    ensure_radmin_lan_started,
    find_show_records_pos,
    recover_blank_register,
)
from .paths import atomic_write_text
from .voucher_parser import parse_invoice_filename

VOUCHER_TOKEN_RE = re.compile(r"PUR-\d{4}-\d{5,7}", re.I)
MONEY_TOKEN_RE = re.compile(r"^-?\d{1,3}(?:,\d{3})*(?:\.\d{1,4})?$|^-?\d+(?:\.\d{1,4})?$")
DIFF_THRESHOLD = Decimal("0.001")  # 用户要求：相差 0.1 分（0.001）即列入差异表


def _to_dec(val: Any) -> Decimal | None:
    if val is None or isinstance(val, bool):
        return None
    s = re.sub(r"[^\d.\-]", "", str(val).replace(",", "").strip())
    if not s or s in ("-", "."):
        return None
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def _fmt_num(val: Decimal | None) -> str:
    if val is None:
        return ""
    return f"{val:.2f}"


def _detect_columns_and_data_band(erp_entry_mod, log_fn: Callable[[str], None]) -> dict[str, Any]:
    """用本地 RapidOCR 扫描表头一次，自动定位 4 列（凭证号 + 3 金额）的精确 x 范围与数据区 y 范围。"""
    from PIL import ImageGrab

    _sx, show_y = find_show_records_pos()
    header_top = max(120, show_y + 25)
    header_bottom = min(560, show_y + 180)

    # 默认兜底（1920x1080 DPI 125%，用户已收起 Ribbon 并拉宽 PurchaseVoucherNo）
    layout = {
        "vno_x": (10, 210),
        "amt_x": (665, 815),
        "vat_x": (815, 955),
        "bill_x": (955, 1080),
        "data_top": show_y + 150,
        "data_bottom": 890,
        "show_y": show_y,
    }

    engine = erp_entry_mod._ocr_engine() if hasattr(erp_entry_mod, "_ocr_engine") else None
    if engine is None:
        log_fn("[滚屏快查] 本地 OCR 未就绪，使用默认列坐标")
        return layout

    try:
        hdr_img = ImageGrab.grab(bbox=(0, header_top, 1250, header_bottom)).convert("RGB")
        hdr_2x = hdr_img.resize((hdr_img.width * 2, hdr_img.height * 2))
        tokens = engine.recognize(hdr_2x, 1)
        amt_cx = vat_cx = bill_cx = vno_cx = None
        hdr_max_y = 0
        for t in tokens:
            txt = (t.text or "").strip().lower()
            x0, y0, x1, y1 = t.box
            cx = int(((x0 + x1) / 2.0) * hdr_img.width)
            cy_abs = header_top + int(y1 * hdr_img.height)
            if "purchasevoucher" in txt or "voucherno" in txt:
                vno_cx = cx
                hdr_max_y = max(hdr_max_y, cy_abs)
            elif "amount before" in txt or ("amount" in txt and "before" in txt):
                amt_cx = cx
                hdr_max_y = max(hdr_max_y, cy_abs)
            elif "total vat" in txt or ("vat" in txt and "amount" in txt):
                vat_cx = cx
                hdr_max_y = max(hdr_max_y, cy_abs)
            elif "bill amount" in txt or txt == "bill":
                bill_cx = cx
                hdr_max_y = max(hdr_max_y, cy_abs)

        if amt_cx and vat_cx and bill_cx:
            w1 = max(55, (vat_cx - amt_cx) // 2)
            w2 = max(55, (bill_cx - vat_cx) // 2)
            layout["amt_x"] = (amt_cx - w1, (amt_cx + vat_cx) // 2)
            layout["vat_x"] = ((amt_cx + vat_cx) // 2, (vat_cx + bill_cx) // 2)
            layout["bill_x"] = ((vat_cx + bill_cx) // 2, bill_cx + w2)
        if vno_cx:
            layout["vno_x"] = (max(0, vno_cx - 95), vno_cx + 110)
        if hdr_max_y > header_top + 20:
            layout["data_top"] = hdr_max_y + 18

        # 同时探测底部 No of Invoices 汇总条的 y，避开把底部总计当成明细行
        foot_img = ImageGrab.grab(bbox=(400, 820, 720, 955)).convert("RGB")
        foot_2x = foot_img.resize((foot_img.width * 2, foot_img.height * 2))
        for t in engine.recognize(foot_2x, 1):
            if "no of invoices" in (t.text or "").lower():
                y0 = int(t.box[1] * foot_img.height)
                layout["data_bottom"] = max(layout["data_top"] + 120, 820 + y0 - 8)
                break
    except Exception as exc:
        log_fn(f"[滚屏快查] 表头自动标定异常（使用兜底坐标）：{exc}")

    log_fn(
        f"[滚屏快查] 列标定完成：VoucherNo={layout['vno_x']} | Amount={layout['amt_x']} "
        f"| VAT={layout['vat_x']} | Bill={layout['bill_x']} | y=({layout['data_top']}..{layout['data_bottom']})"
    )
    return layout


def _ocr_visible_register_rows(engine, layout: dict[str, Any]) -> list[dict[str, Any]]:
    """截当前屏幕 Register 的凭证号列 + 3 金额列，用本地 RapidOCR 解析每行数据。"""
    from PIL import ImageGrab

    y0 = layout["data_top"]
    y1 = layout["data_bottom"]
    vx0, vx1 = layout["vno_x"]
    ax0, ax1 = layout["amt_x"]
    tx0, tx1 = layout["vat_x"]
    bx0, bx1 = layout["bill_x"]

    # 1. 截左侧凭证号列
    v_img = ImageGrab.grab(bbox=(vx0, y0, vx1, y1)).convert("RGB")
    v_2x = v_img.resize((v_img.width * 2, v_img.height * 2))
    v_tokens = engine.recognize(v_2x, 1)

    vno_rows: list[tuple[float, str]] = []
    for t in v_tokens:
        raw = re.sub(r"\s+", "", str(t.text or "")).upper()
        m = VOUCHER_TOKEN_RE.search(raw)
        if not m:
            continue
        cy = ((t.box[1] + t.box[3]) / 2.0) * v_img.height
        vno_rows.append((cy, m.group(0)))

    if not vno_rows:
        return []

    # 2. 截右侧三金额合并区域（一次 OCR 读 3 列，快且准）
    m_left = max(0, ax0 - 5)
    m_right = bx1 + 5
    m_img = ImageGrab.grab(bbox=(m_left, y0, m_right, y1)).convert("RGB")
    m_2x = m_img.resize((m_img.width * 2, m_img.height * 2))
    m_tokens = engine.recognize(m_2x, 1)

    # 按 y 中心归类到最近的凭证号行
    row_buckets: dict[int, dict[str, Decimal]] = {i: {} for i in range(len(vno_rows))}
    for t in m_tokens:
        txt = re.sub(r"\s+", "", str(t.text or ""))
        if not MONEY_TOKEN_RE.match(txt):
            continue
        dec = _to_dec(txt)
        if dec is None:
            continue
        cx_abs = m_left + ((t.box[0] + t.box[2]) / 2.0) * m_img.width
        cy = ((t.box[1] + t.box[3]) / 2.0) * m_img.height

        # 归属列
        if ax0 - 8 <= cx_abs < ax1 + 4:
            col = "amount"
        elif tx0 - 4 <= cx_abs < tx1 + 4:
            col = "vat"
        elif bx0 - 4 <= cx_abs <= bx1 + 10:
            col = "bill"
        else:
            continue

        # 找最近的凭证号行（容差 ±18px）
        best_i = -1
        best_dy = 19.0
        for i, (vy, _vno) in enumerate(vno_rows):
            dy = abs(cy - vy)
            if dy < best_dy:
                best_dy = dy
                best_i = i
        if best_i >= 0:
            row_buckets[best_i][col] = dec

    parsed: list[dict[str, Any]] = []
    for i, (_vy, vno) in enumerate(vno_rows):
        b = row_buckets[i]
        if "amount" in b and "vat" in b and "bill" in b:
            amt, vat, bill = b["amount"], b["vat"], b["bill"]
            math_ok = abs((amt + vat) - bill) <= Decimal("0.05")
            parsed.append({
                "voucher_no": vno,
                "amount": str(amt),
                "vat": str(vat),
                "bill": str(bill),
                "math_ok": math_ok,
            })
    return parsed


def scrape_register_all_rows(
    erp_entry_mod,
    output_dir: Path,
    log_fn: Callable[[str], None],
    stop_check: Callable[[], bool] | None = None,
    max_scrolls: int = 180,
) -> dict[str, dict[str, Any]]:
    """滚屏采集 VAT Purchase Register 全部行的三金额并持久化到 register-oct-amounts.json。"""
    ensure_radmin_lan_started(erp_entry_mod=erp_entry_mod, log_fn=log_fn)
    dismiss_erp_popups(erp_entry_mod, log_fn)

    reg = erp_entry_mod.wait_for("VAT Purchase Register", seconds=20.0) if hasattr(erp_entry_mod, "wait_for") else erp_entry_mod.find("VAT Purchase Register")
    if reg is None:
        raise RuntimeError("未找到 VAT Purchase Register 窗口，无法滚屏采集金额")
    erp_entry_mod.activate(reg, maximize=True)
    time.sleep(0.8)

    # 若筛选栏开着（之前查某张单票留下的过滤），点底部 Search 关掉以显示全部 ~696 张
    if _find_filter_row_y() is not None:
        sx, sy = REGISTER_COORDS["search_btn"]
        log_fn(f"[滚屏快查] 检测到 Search 筛选栏处于展开状态，点击 Search ({sx}, {sy}) 恢复全部记录显示")
        erp_entry_mod.click(sx, sy, wait=1.2)
        dismiss_erp_popups(erp_entry_mod, log_fn)

    # 留一张起始全屏截图方便复核
    try:
        from PIL import ImageGrab
        shot_dir = output_dir / "screens"
        shot_dir.mkdir(parents=True, exist_ok=True)
        ImageGrab.grab().save(shot_dir / "register-scroll-start.png")
    except Exception:
        pass

    engine = erp_entry_mod._ocr_engine() if hasattr(erp_entry_mod, "_ocr_engine") else None
    if engine is None:
        raise RuntimeError("本地 RapidOCR 引擎不可用，无法滚屏采集 Register 金额")

    layout = _detect_columns_and_data_band(erp_entry_mod, log_fn)

    # 点进表格并按 Esc 退出单元格编辑态，再滚到最顶部（注意：编辑态下滚轮/翻页会被单元格吃掉）
    grid_cx = 450
    grid_cy = (layout["data_top"] + layout["data_bottom"]) // 2
    erp_entry_mod.click(grid_cx, layout["data_top"] + 35, wait=0.4)
    keys_mod = getattr(erp_entry_mod, "keys", None)
    if keys_mod is not None:
        keys_mod.tap("esc", 0.25)
        keys_mod.chord("ctrl", "home")
        time.sleep(0.5)
        keys_mod.tap("esc", 0.25)

    def _tap_vk_pagedown() -> None:
        import ctypes
        u32 = ctypes.windll.user32
        VK_NEXT = 0x22
        KEYEVENTF_KEYUP = 0x0002
        u32.keybd_event(VK_NEXT, 0, 0, 0)
        time.sleep(0.05)
        u32.keybd_event(VK_NEXT, 0, KEYEVENTF_KEYUP, 0)
        time.sleep(0.5)

    def _scroll_down_grid(use_pagedown: bool = False) -> None:
        if use_pagedown:
            if keys_mod is not None:
                keys_mod.tap("esc", 0.15)
            _tap_vk_pagedown()
            return
        if hasattr(erp_entry_mod, "_wheel"):
            # erp_entry._wheel 逐格发 -120 滚轮消息，6 格约翻 7~8 行（留 2~3 行重叠防漏行）
            erp_entry_mod._wheel(grid_cx, grid_cy, 6)
            return
        for _ in range(6):
            _scroll_at(grid_cx, grid_cy, notches=-1)
            time.sleep(0.1)
        time.sleep(0.4)

    collected: dict[str, dict[str, Any]] = {}
    stale_rounds = 0
    prev_sig: tuple[str, ...] = ()
    prefer_pagedown = False

    def _has_any_rows() -> bool:
        return bool(_ocr_visible_register_rows(engine, layout))

    log_fn("[滚屏快查] 开始滚屏采集 VAT Purchase Register 全部凭证三金额...")
    for step in range(1, max_scrolls + 1):
        if stop_check and stop_check():
            log_fn("[滚屏快查] 收到停止指令，中断采集")
            break

        dismiss_erp_popups(erp_entry_mod, log_fn)
        vis = _ocr_visible_register_rows(engine, layout)
        if not vis:
            # 列表变空了（网络断开 / Error on Retrieving）→ 触发 Radmin + Show Records 恢复
            log_fn(f"[滚屏快查] 第 {step} 屏未读到数据行，检查网络并触发 Show Records 刷新恢复...")
            ok, msg = recover_blank_register(erp_entry_mod, _has_any_rows, max_retries=15, log_fn=log_fn)
            if not ok:
                log_fn(f"[滚屏快查] 刷新恢复失败：{msg}")
                break
            vis = _ocr_visible_register_rows(engine, layout)

        for row in vis:
            vno = row["voucher_no"]
            old = collected.get(vno)
            if old is None or (not old.get("math_ok") and row.get("math_ok")):
                collected[vno] = row

        cur_sig = tuple(r["voucher_no"] for r in vis)
        if cur_sig == prev_sig:
            stale_rounds += 1
            if stale_rounds == 1:
                # 偶发 1 次未翻动：重新激活 Register 并用 VK_NEXT(PageDown) 补翻一次
                try:
                    erp_entry_mod.activate(reg, maximize=True)
                except Exception:
                    pass
                log_fn(f"[滚屏快查] 第 {step} 屏未翻动，尝试 VK_NEXT 翻页...")
                _scroll_down_grid(use_pagedown=True)
                continue
            elif stale_rounds >= 3:
                log_fn(f"[滚屏快查] 已滚动到底部（连续 3 次屏幕未变化），共采集 {len(collected)} 张凭证。")
                break
        else:
            stale_rounds = 0
            prev_sig = cur_sig

        if step % 15 == 0:
            log_fn(f"[滚屏快查] 滚屏进度：第 {step} 屏，已累计采集 {len(collected)} 张凭证...")

        _scroll_down_grid(use_pagedown=prefer_pagedown)

    out_json = output_dir / "register-oct-amounts.json"
    atomic_write_text(out_json, json.dumps(collected, ensure_ascii=False, indent=2))
    log_fn(f"[滚屏快查] 采集结果已落盘：{out_json}（共 {len(collected)} 张）")
    return collected


def _write_three_amount_excel(
    xlsx_path: Path,
    diffs: list[dict[str, Any]],
    all_rows: list[dict[str, Any]],
) -> None:
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = openpyxl.Workbook()

    headers = [
        "序号",
        "子文件夹",
        "ERP 凭证号",
        "发票号",
        "原发票文件名",
        "ERP 税前 (Amount Before Tax)",
        "票面税前",
        "税前差额",
        "ERP 税额 (Total VAT)",
        "票面税额",
        "税额差额",
        "ERP 总额 (Bill Amount)",
        "票面总额",
        "总额差额",
        "票面数据来源",
        "差异说明",
    ]

    hdr_fill = PatternFill("solid", fgColor="1A365D")
    hdr_font = Font(bold=True, color="FFFFFF", size=11)
    diff_fill = PatternFill("solid", fgColor="FFF1F2")
    ok_fill = PatternFill("solid", fgColor="F0FDF4")

    def _populate(ws, rows: list[dict[str, Any]], highlight_diff: bool) -> None:
        ws.append(headers)
        for col_idx in range(1, len(headers) + 1):
            c = ws.cell(row=1, column=col_idx)
            c.fill = hdr_fill
            c.font = hdr_font
            c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.freeze_panes = "A2"
        ws.row_dimensions[1].height = 26

        for idx, r in enumerate(rows, start=1):
            ws.append([
                idx,
                r.get("folder", ""),
                r.get("voucher_no", ""),
                r.get("invoice_no", ""),
                r.get("filename", ""),
                r.get("erp_amount", ""),
                r.get("pdf_amount", ""),
                r.get("diff_amount", ""),
                r.get("erp_vat", ""),
                r.get("pdf_vat", ""),
                r.get("diff_vat", ""),
                r.get("erp_bill", ""),
                r.get("pdf_bill", ""),
                r.get("diff_bill", ""),
                r.get("source", ""),
                r.get("note", ""),
            ])
            row_fill = diff_fill if (highlight_diff or r.get("is_diff")) else ok_fill
            for col_idx in range(1, len(headers) + 1):
                cell = ws.cell(row=idx + 1, column=col_idx)
                cell.fill = row_fill
                if col_idx in (1, 3, 4, 15):
                    cell.alignment = Alignment(horizontal="center", vertical="center")
                elif 6 <= col_idx <= 14:
                    cell.alignment = Alignment(horizontal="right", vertical="center")
                else:
                    cell.alignment = Alignment(horizontal="left", vertical="center")

        widths = [6, 32, 18, 18, 36, 16, 14, 12, 16, 14, 12, 16, 14, 12, 14, 42]
        for i, w in enumerate(widths, start=1):
            ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w

    ws_diff = wb.active
    ws_diff.title = "金额差异明细(>=0.1分)"
    _populate(ws_diff, diffs, highlight_diff=True)

    ws_all = wb.create_sheet("10月份全部核对汇总")
    _populate(ws_all, all_rows, highlight_diff=False)

    xlsx_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = xlsx_path.with_suffix(".xlsx.tmp")
    wb.save(tmp)
    if xlsx_path.exists():
        try:
            xlsx_path.unlink()
        except OSError:
            pass
    tmp.replace(xlsx_path)


def audit_october_three_amounts(
    oct_dir: Path,
    erp_rows: dict[str, dict[str, Any]],
    cfg: InspectConfig,
    bridge: QuickDiceBridge,
    desktop_xlsx: Path,
    log_fn: Callable[[str], None],
    stop_check: Callable[[], bool] | None = None,
) -> tuple[Path, int, int]:
    """把 10 月份所有 PDF 的三金额与 Register 滚屏结果逐一比对，相差 >= 0.001（0.1 分）全部写入桌面 Excel。"""
    pdfs = scan_invoice_pdfs(oct_dir)
    out_dir = cfg.resolved_output_dir()
    cache_dir = out_dir / "pdf-cache"
    entry_cache = bridge.load_entry_data()
    qr_mod = bridge.import_module("quickdice.zatca_qr")

    log_fn(f"[三金额核对] 共扫描到 {len(pdfs)} 张 10 月份 PDF，开始逐张比对三金额（阈值 0.001 = 0.1 分）...")

    all_rows: list[dict[str, Any]] = []
    diffs: list[dict[str, Any]] = []

    for idx, pdf_path in enumerate(pdfs, start=1):
        if stop_check and stop_check():
            log_fn("[三金额核对] 收到停止指令，保存当前进度后退出")
            break

        parsed = parse_invoice_filename(pdf_path.stem, cfg.voucher_prefix)
        vno = parsed.voucher_no
        inv_no = parsed.invoice_no
        try:
            rel_folder = str(pdf_path.parent.relative_to(oct_dir))
        except Exception:
            rel_folder = pdf_path.parent.name

        erp = erp_rows.get(vno) if vno else None
        e_amt = _to_dec(erp.get("amount")) if erp else None
        e_vat = _to_dec(erp.get("vat")) if erp else None
        e_bill = _to_dec(erp.get("bill")) if erp else None

        sha = sha256_file(pdf_path)
        p_amt: Decimal | None = None
        p_vat: Decimal | None = None
        p_bill: Decimal | None = None
        source = ""

        # 1. 优先读本地 pdf-cache（不花钱、毫秒级）
        cf = cache_dir / f"{sha}.json"
        if cf.is_file():
            try:
                c = json.loads(cf.read_text(encoding="utf-8"))
                p_amt = _to_dec(c.get("amount_total"))
                p_vat = _to_dec(c.get("vat_total"))
                p_bill = _to_dec(c.get("grand_total"))
                if p_amt is None and p_bill is not None and p_vat is not None:
                    p_amt = p_bill - p_vat
                if p_bill is not None or p_vat is not None:
                    source = "本地AI缓存"
                    inv_no = str(c.get("invoice_no") or inv_no or "").strip()
            except Exception:
                pass

        # 2. 若无缓存，先试免费 ZATCA 二维码；与 ERP 三金额全一致则秒过，不一致再调 AI 精读确认
        if not source and qr_mod and hasattr(qr_mod, "scan_pdf"):
            try:
                qr = qr_mod.scan_pdf(pdf_path)
                if isinstance(qr, dict) and qr.get("status") == "ok":
                    qf = qr.get("fields") or {}
                    q_bill = _to_dec(qf.get("invoice_total"))
                    q_vat = _to_dec(qf.get("vat_amount"))
                    if q_bill is not None and q_vat is not None:
                        q_amt = q_bill - q_vat
                        if (
                            e_amt is not None
                            and e_vat is not None
                            and e_bill is not None
                            and abs(e_amt - q_amt) < DIFF_THRESHOLD
                            and abs(e_vat - q_vat) < DIFF_THRESHOLD
                            and abs(e_bill - q_bill) < DIFF_THRESHOLD
                        ):
                            p_amt, p_vat, p_bill = q_amt, q_vat, q_bill
                            source = "ZATCA二维码"
            except Exception:
                pass

        # 3. 无二维码或二维码与 ERP 不一致 → 调 AI 精读原发票 PDF（自动落入 pdf-cache，后续 13 项核对直接复用）
        if not source:
            try:
                ai = recognize_invoice_pdf(pdf_path, sha, out_dir, bridge)
                p_amt = _to_dec(ai.get("amount_total"))
                p_vat = _to_dec(ai.get("vat_total"))
                p_bill = _to_dec(ai.get("grand_total"))
                if p_amt is None and p_bill is not None and p_vat is not None:
                    p_amt = p_bill - p_vat
                inv_no = str(ai.get("invoice_no") or inv_no or "").strip()
                source = f"AI({(ai.get('_meta') or {}).get('provider', 'vision')})"
            except Exception as exc:
                source = f"AI失败:{str(exc)[:30]}"

        # 计算差额与差异判定（阈值 0.001 = 0.1 分）
        notes: list[str] = []
        is_diff = False

        if not vno:
            is_diff = True
            notes.append("文件名未解析出凭证号")
        elif erp is None:
            is_diff = True
            notes.append("ERP Register 列表中未找到该凭证号")
        elif p_bill is None and p_vat is None and p_amt is None:
            is_diff = True
            notes.append(f"原发票金额读取失败({source})")
        else:
            d_amt = (e_amt - p_amt) if (e_amt is not None and p_amt is not None) else None
            d_vat = (e_vat - p_vat) if (e_vat is not None and p_vat is not None) else None
            d_bill = (e_bill - p_bill) if (e_bill is not None and p_bill is not None) else None

            if d_amt is not None and abs(d_amt) >= DIFF_THRESHOLD:
                is_diff = True
                notes.append(f"税前差 {d_amt:+.3f}")
            if d_vat is not None and abs(d_vat) >= DIFF_THRESHOLD:
                is_diff = True
                notes.append(f"VAT差 {d_vat:+.3f}")
            if d_bill is not None and abs(d_bill) >= DIFF_THRESHOLD:
                is_diff = True
                notes.append(f"总额差 {d_bill:+.3f}")
            if erp and not erp.get("math_ok"):
                notes.append("ERP滚屏OCR行未过自校验(建议复核)")

        d_amt_s = f"{(e_amt - p_amt):+.3f}" if (e_amt is not None and p_amt is not None) else ""
        d_vat_s = f"{(e_vat - p_vat):+.3f}" if (e_vat is not None and p_vat is not None) else ""
        d_bill_s = f"{(e_bill - p_bill):+.3f}" if (e_bill is not None and p_bill is not None) else ""

        rec = {
            "folder": rel_folder,
            "voucher_no": vno,
            "invoice_no": inv_no,
            "filename": pdf_path.name,
            "erp_amount": _fmt_num(e_amt),
            "pdf_amount": _fmt_num(p_amt),
            "diff_amount": d_amt_s,
            "erp_vat": _fmt_num(e_vat),
            "pdf_vat": _fmt_num(p_vat),
            "diff_vat": d_vat_s,
            "erp_bill": _fmt_num(e_bill),
            "pdf_bill": _fmt_num(p_bill),
            "diff_bill": d_bill_s,
            "source": source,
            "note": "；".join(notes) if notes else "完全一致",
            "is_diff": is_diff,
        }
        all_rows.append(rec)
        if is_diff:
            diffs.append(rec)

        if idx % 25 == 0 or idx == len(pdfs):
            log_fn(f"[三金额核对] 进度 {idx}/{len(pdfs)} ｜ 累计发现差异/缺失：{len(diffs)} 张")
        if idx % 100 == 0 or idx == len(pdfs):
            try:
                _write_three_amount_excel(desktop_xlsx, diffs, all_rows)
            except Exception as exc:
                log_fn(f"[警告] 写入桌面 Excel 失败：{exc}")

    log_fn(f"[三金额核对完成] 共核对 {len(all_rows)} 张，发现差异/缺失 {len(diffs)} 张，已输出桌面 Excel：{desktop_xlsx}")
    return desktop_xlsx, len(all_rows), len(diffs)

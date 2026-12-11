"""ERP 单票核对与自动纠错执行器。

复用 QuickDice-AI-Project\\scripts\\erp_entry.py 的实测坐标与底层能力，
按用户确认的规则执行：
- 模式 1（audit_only）：只读采集 13 项 → 比对 → 点 Back 退出。
- 模式 2（audit_and_fix）：采集 → 比对 → 精准纠错（表头 / 供应商详情 / Other Details / 明细最多重试 3 次 / PDF 附件）→ Save & Close。
- 已审核/已过账锁定单：只核对并记录，不修改。
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import re
import time
from typing import Callable

from .ai_reader import read_attachment_page_from_screen, read_erp_bottom_totals_from_screen
from .bridge import QuickDiceBridge
from .comparator import (
    _norm_alnum,
    compare_invoice,
    compute_supplier_detail_patches,
    line_facts,
    master_renamed,
    tune_lines_for_vat_and_total,
)
from .config import InspectConfig
from .erp_locator import ErpVoucherLocator
from .models import (
    CheckItem,
    CheckStatus,
    ErpSnapshot,
    InspectMode,
    InspectResult,
    InvoiceExpected,
    LineItemData,
    SupplierDetailsData,
)
from .network_guard import discard_edit_form, dismiss_erp_popups


def _norm_invoice_no(s: str) -> str:
    return re.sub(r"[^0-9A-Z]", "", str(s or "").upper())


def invoice_no_mismatch(expected: str, actual: str, filename_no: str = "") -> str:
    """票面发票号与 ERP 表单发票号都读到、规整后仍不同 → 返回说明；读不到任一边返回空（不拦，交给后续比对）。

    filename_no：文件名 PUR-…=MMDD=<票号> 里的票号（录票时按 ERP 实际写入的值改名）。ERP 与它一致就是同一张票，
    哪怕 AI 读票面读成了别的号（2026-12-06 实测 020392/020409/020444/020469：票面印着订单号等多个号码）。
    """
    e, a, f = _norm_invoice_no(expected), _norm_invoice_no(actual), _norm_invoice_no(filename_no)
    if not e or not a or e == a or (f and f == a):
        return ""
    return f"票面 {expected} ≠ ERP {actual}"


def filename_invoice_no(filename: str, voucher_prefix: str = "") -> str:
    """从文件名取票号（PUR-2026-020469=1112=5254.pdf → 5254）；只认带凭证号的已录文件名，取不到返回空。"""
    m = re.match(r"^[A-Z]{2,5}-\d{4}-\d{4,}=\d{4}=(.+)$", Path(str(filename or "")).stem.strip(), re.I)
    return m.group(1).strip() if m else ""


# 补传附件时 ERP 的明确失败提示（2026-12-07 实测原文：Error Occured... Please try again. / 文件“…”正由另一进程使用）
_ATTACH_ERROR_MARKERS = ("error occured", "error occurred", "another process", "另一进程")
ATTACH_EXISTS = "ERP 提示凭证已有附件（A Document exists）"


def _dismiss_file_picker_dialog(erp, log_fn: Callable[[str], None] | None = None) -> bool:
    """检测并取消「Please select the PDF Document to Attach」文件选择弹窗。

    核对阶段（只看附件）：如果一打开 Attach 就弹出选文件框，说明该凭证没有附件；
    erp_entry.drain_dialogs 会刻意跳过选文件框，所以必须在这里主动点「取消/Cancel」关掉，
    否则它会一直模态阻塞 Document Viewer 和整个表单。
    """
    if erp is None:
        return False
    dismissed = False
    try:
        for w in erp.windows():
            try:
                if w.class_name() != "#32770" or not w.is_visible():
                    continue
                title = (w.window_text() or "").lower()
                is_picker = "pdf document to attach" in title or "打开" in title or "open" in title
                cancel_btn = None
                has_edit_1148 = False
                for child in w.descendants():
                    try:
                        cls = child.class_name()
                        cid = child.control_id()
                        txt = (child.window_text() or "").strip().lower()
                        if cls == "Edit" and cid == 1148:
                            has_edit_1148 = True
                        if cls == "Button" and (cid == 2 or "cancel" in txt or "取消" in txt):
                            cancel_btn = child
                    except Exception:
                        continue
                if not (is_picker or has_edit_1148):
                    continue
                if log_fn:
                    log_fn(f"[附件] 检测到文件选择弹窗「{w.window_text()}」，激活并强制取消关闭")
                # 先激活弹窗，再用 Win32 WM_CLOSE (IDCANCEL) 关闭，避免被其他窗口遮挡导致鼠标点击落空
                try:
                    erp.activate(w)
                except Exception:
                    pass
                try:
                    import win32con
                    import win32gui

                    win32gui.PostMessage(w.handle, win32con.WM_CLOSE, 0, 0)
                    time.sleep(0.5)
                    if win32gui.IsWindow(w.handle) and cancel_btn is not None:
                        cancel_btn.click_input()
                    for _ in range(10):
                        if not win32gui.IsWindow(w.handle):
                            break
                        time.sleep(0.3)
                except Exception:
                    if cancel_btn is not None:
                        cancel_btn.click_input()
                    else:
                        keys_mod = getattr(erp, "keys", None)
                        if keys_mod is not None:
                            keys_mod.tap("esc", 0.3)
                dismissed = True
            except Exception:
                continue
    except Exception:
        pass
    return dismissed


class ErpInspector:
    """协调单张与批量发票的 ERP 核对与纠错。"""

    def __init__(
        self,
        cfg: InspectConfig,
        bridge: QuickDiceBridge,
        log_fn: Callable[[str], None] | None = None,
        stop_check: Callable[[], bool] | None = None,
        pause_check: Callable[[], None] | None = None,
    ):
        self.cfg = cfg
        self.bridge = bridge
        self.log = log_fn or (lambda msg: None)
        self.stop_check = stop_check or (lambda: False)
        self.pause_check = pause_check or (lambda: None)
        self._erp = bridge.import_module("erp_entry")
        self._verified_suppliers: set[str] = set()  # 本批已核对齐全的供应商代码记忆

    def inspect_one(self, expected: InvoiceExpected, prev_result: InspectResult | None = None) -> InspectResult:
        """对单张原发票执行完整 ERP 核对（带断点记忆：已通过的子项直接沿用，不再重复点开）。"""
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        mode = self.cfg.mode

        # 断点记忆：把上次已经「一致 / 已自动修正 / 已跳过」的子项提出来，避免重复点开供应商详情页和附件
        passed_statuses = {CheckStatus.MATCH, CheckStatus.FIXED, CheckStatus.SKIPPED}
        done_checks: dict[str, CheckItem] = {}
        if prev_result and prev_result.checks:
            for c in prev_result.checks:
                if c.status in passed_statuses:
                    done_checks[c.key] = c
            if done_checks:
                self.log(f"[记忆] {expected.voucher_no} 已有 {len(done_checks)} 项核对通过，本次跳过这些项，只处理未完成项")

        if not expected.voucher_no:
            return InspectResult(
                voucher_no="",
                invoice_no=expected.invoice_no,
                pdf_path=expected.pdf_path,
                mode=mode,
                overall_status="失败",
                error="文件名未解析出 ERP 凭证号（PUR-... 或后缀数字），请先补充凭证号",
                checked_at=now_str,
            )

        if self._erp is None:
            return InspectResult(
                voucher_no=expected.voucher_no,
                invoice_no=expected.invoice_no,
                pdf_path=expected.pdf_path,
                mode=mode,
                overall_status="失败",
                error="未能加载 QuickDice-AI-Project 的 erp_entry 模块，请检查复用项目路径",
                checked_at=now_str,
            )

        self.pause_check()
        if self.stop_check():
            return InspectResult(
                voucher_no=expected.voucher_no,
                invoice_no=expected.invoice_no,
                pdf_path=expected.pdf_path,
                mode=mode,
                overall_status="失败",
                error="用户已终止任务",
                checked_at=now_str,
            )

        # 锁定英文输入法
        input_mod = self.bridge.import_module("quickdice.erp.input_method")
        guard_ctx = input_mod.InputGuard() if (input_mod and hasattr(input_mod, "InputGuard")) else _NoopCtx()

        with guard_ctx:
            # 开工前快速清场：先取消残留文件选择弹窗，再直接按坐标关掉残留 Document Viewer（不用慢 UIA cleanup_leftovers）
            _dismiss_file_picker_dialog(self._erp, self.log)
            try:
                leftover_viewer = self._erp.find("Document Viewer")
                if leftover_viewer is not None:
                    self.log("[清场] 检测到残留 Document Viewer，点击 Close (535, 992) 关闭")
                    self._erp.activate(leftover_viewer, maximize=True)
                    close_btn = getattr(self._erp, "VIEWER_CLOSE", (535, 992))
                    self._erp.click(close_btn[0], close_btn[1], wait=1.2)
            except Exception as exc:
                self.log(f"[清场] 清理残留 Document Viewer 忽略瞬时异常：{exc}")
            _dismiss_file_picker_dialog(self._erp, self.log)
            locator = ErpVoucherLocator(
                self._erp,
                max_refresh_retries=self.cfg.max_refresh_retries,
                log_fn=self.log,
                bridge=self.bridge,
                output_dir=self.cfg.resolved_output_dir(),
                erp_user_id=self.cfg.erp_user_id,
                erp_password=self.cfg.erp_password,
            )
            loc = locator.open_voucher(expected.voucher_no)
            if not loc.ok or loc.form_window is None:
                return InspectResult(
                    voucher_no=expected.voucher_no,
                    invoice_no=expected.invoice_no,
                    pdf_path=expected.pdf_path,
                    mode=mode,
                    overall_status="失败",
                    error=loc.message,
                    checked_at=now_str,
                )

            form = loc.form_window
            actions: list[str] = []
            line_retries = 0
            saved = False
            try:
                # 强校验：确认打开的表单左上角 Purchase Voucher No 就是我们要核对的这张票，绝不对错单下手
                actual_vno = str(self._erp.read_voucher_no(form) or "").strip().upper()
                if actual_vno and actual_vno != expected.voucher_no.upper():
                    self.log(f"[拦截] 打开了错票！期望 {expected.voucher_no}，实际打开 {actual_vno}，立刻 Back 退出")
                    self._close_without_save(form)
                    return InspectResult(
                        voucher_no=expected.voucher_no,
                        invoice_no=expected.invoice_no,
                        pdf_path=expected.pdf_path,
                        mode=mode,
                        overall_status="失败",
                        error=f"ERP 打开了错误凭证（实际 {actual_vno} ≠ 期望 {expected.voucher_no}），已安全退出",
                        checked_at=now_str,
                    )

                snapshot = self._read_erp_snapshot(form, expected, done_checks=done_checks)
                # 第二道强校验（2026-12-06）：凭证号对了还不够，发票号也必须对得上才允许改。
                # 实测：文件名「00025 2026-08-19.pdf」（票号 00025、未录）被按前缀补成凭证号 PUR-2026-00025，
                # 那是年初另一张真凭证——只查凭证号就会拿这张退款收据去「纠错」不相干的老凭证
                file_no = filename_invoice_no(expected.filename or expected.pdf_path, getattr(self.cfg, "voucher_prefix", ""))
                inv_mismatch = invoice_no_mismatch(expected.invoice_no, snapshot.invoice_no, file_no)
                if (not inv_mismatch and file_no and expected.invoice_no
                        and _norm_invoice_no(file_no) == _norm_invoice_no(snapshot.invoice_no)
                        and _norm_invoice_no(expected.invoice_no) != _norm_invoice_no(file_no)):
                    # ERP 与文件名一致、只有 AI 读数不同：认定同一张票，发票号以 ERP/文件名为准，绝不按 AI 读数去改
                    self.log(f"[发票号] AI 读到 {expected.invoice_no}，与文件名 / ERP 的 {snapshot.invoice_no} 不同，"
                             f"按同一张票继续，发票号不动")
                    expected.invoice_no = str(snapshot.invoice_no).strip()
                if inv_mismatch:
                    self.log(f"[拦截] {expected.voucher_no} 的发票号对不上：{inv_mismatch}，不是同一张票，只读不改，Back 退出")
                    self._close_without_save(form)
                    return InspectResult(
                        voucher_no=expected.voucher_no,
                        invoice_no=expected.invoice_no,
                        pdf_path=expected.pdf_path,
                        mode=mode,
                        overall_status="失败",
                        error=f"发票号对不上（{inv_mismatch}），疑似文件名被误认成凭证号，未做任何修改",
                        checked_at=now_str,
                    )
                checks = compare_invoice(expected, snapshot, self.cfg)
                # 合并记忆中已通过的子项（避免被跳读的项误判为缺失）
                merged_checks: list[CheckItem] = []
                for c in checks:
                    if c.key in done_checks:
                        merged_checks.append(done_checks[c.key])
                    elif c.key == "supplier_details" and expected.supplier_code and expected.supplier_code.upper() in self._verified_suppliers:
                        merged_checks.append(
                            CheckItem("supplier_details", c.label, "与票面一致", "已齐全(同批记忆)", CheckStatus.MATCH)
                        )
                    else:
                        merged_checks.append(c)
                checks = merged_checks
                for note in self._backfill_dates_from_memory(snapshot, done_checks):
                    self.log(f"[记忆] {note}")

                # 记住已核对齐全的供应商，同批后续同供应商票不再重复点开 Ledger
                sd_now = next((c for c in checks if c.key == "supplier_details"), None)
                if sd_now and sd_now.status in (CheckStatus.MATCH, CheckStatus.FIXED) and expected.supplier_code:
                    self._verified_suppliers.add(expected.supplier_code.upper())

                need_fix = (
                    mode == InspectMode.AUDIT_AND_FIX.value
                    and not snapshot.is_locked
                    and any(c.fixable for c in checks)
                )

                if need_fix:
                    checks, actions, line_retries = self._apply_fixes(form, expected, snapshot, checks)
                    if actions:
                        # 打开过详情页后到期日期可能已被重算：保存前恢复成读到的原值（已改过的用新值），绝不把重算值存进去
                        fixed = {c.key for c in checks if c.status == CheckStatus.FIXED}
                        note = self._confirm_other_dates(form, {
                            key: str(getattr(expected, key) or "") if key in fixed else str(getattr(snapshot, key) or "")
                            for key, *_ in self._OTHER_DATES
                        })
                        if note:
                            actions.append(note)
                        self.log(f"[保存] {expected.voucher_no} 纠错完成，正在 Save & Close...")
                        saved, save_err = self._save_and_close(form, expected.voucher_no)
                        if not saved:
                            self.log(f"[保存失败] {expected.voucher_no}：{save_err}，点 Back 放弃本次修改")
                            self._mark_unsaved(checks, actions, save_err)
                            self._close_without_save(form)
                    else:
                        self._close_without_save(form)
                else:
                    self._close_without_save(form)

                overall = self._summarize_status(checks, actions)
                return InspectResult(
                    voucher_no=expected.voucher_no,
                    invoice_no=expected.invoice_no,
                    pdf_path=expected.pdf_path,
                    mode=mode,
                    overall_status=overall,
                    checks=checks,
                    actions_taken=actions,
                    line_retry_count=line_retries,
                    saved_to_erp=saved,
                    checked_at=now_str,
                )
            except Exception as exc:
                self.log(f"[异常] {expected.voucher_no} 处理出错：{exc}")
                try:
                    self._close_without_save(form)
                except Exception:
                    pass
                return InspectResult(
                    voucher_no=expected.voucher_no,
                    invoice_no=expected.invoice_no,
                    pdf_path=expected.pdf_path,
                    mode=mode,
                    overall_status="失败",
                    error=f"{type(exc).__name__}: {exc}",
                    checked_at=now_str,
                )
            except BaseException as exc:
                # 用户点了终止（keys.StopRequested，故意不继承 Exception，不会被中途吞掉）：
                # 当前凭证 Back 退出、不保存，交回界面停下（2026-12-06 用户要求终止要及时）
                if type(exc).__name__ != "StopRequested":
                    raise
                self.log(f"[终止] {expected.voucher_no} 已在键鼠动作前停下，Back 退出、不保存")
                try:
                    self._close_without_save(form)
                except Exception:
                    pass
                return InspectResult(
                    voucher_no=expected.voucher_no,
                    invoice_no=expected.invoice_no,
                    pdf_path=expected.pdf_path,
                    mode=mode,
                    overall_status="失败",
                    error="用户已终止任务（未保存）",
                    checked_at=now_str,
                )

    def _read_erp_snapshot(
        self,
        form,
        expected: InvoiceExpected,
        done_checks: dict[str, CheckItem] | None = None,
    ) -> ErpSnapshot:
        """只读采集 ERP 表单的未完成核对项（已在记忆中通过的页签/弹窗自动跳过）。"""
        done = done_checks or {}
        erp = self._erp
        snap = ErpSnapshot()

        self.log(f"[读取] 正在读取 {expected.voucher_no} 的 Purchase Details 表头...")
        # ERP 会记住上一张票停留的页签，新表单可能直接打开在 Other Details：两页日期框坐标重叠，
        # 不切页就会把 Due Date 当成 Voucher Date（2026-12-02 实测 020188 读到 18-Nov）
        self._goto_tab(form, "purchase")
        for attempt in range(8):  # 表单刚打开时字段还没加载，读到全空就等（2026-12-04 实测 020318 读空后照样改了日期并保存）
            snap.voucher_no = str(erp.read_voucher_no(form) or expected.voucher_no).strip()
            snap.invoice_no = str(erp.read_near(form, 120, 165) or "").strip()
            snap.voucher_date = str(erp.read_near(form, 400, 114) or "").strip()
            snap.invoice_date = str(erp.read_near(form, 400, 165) or "").strip()
            snap.supply_date = str(erp.read_near(form, 400, 275) or "").strip()
            snap.supplier_code = str(erp.read_supplier_code(form) or "").strip()
            if snap.invoice_no or snap.supplier_code:
                break
            self.log(f"[读取] 表头还是空的，等 3 秒重读（第 {attempt + 1}/8 次）")
            time.sleep(3.0)
        else:
            raise RuntimeError("表头一直读不出来，放弃本票不保存")
        self._check_form_voucher(expected.voucher_no)
        snap.supplier_name = str(erp.read_near(form, 1020, 114) or "").strip()
        snap.supplier_vat = str(erp.read_near(form, 880, 165) or "").strip()

        # Other Details 页签：4 项都已通过/跳过时不再切换页签
        self.pause_check()
        other_keys = ("effective_date", "due_date", "purchase_account", "cost_center")
        if all(k in done for k in other_keys):
            self.log("[记忆跳过] Other Details 4 项均已通过/跳过，不再切页签")
        else:
            self.log(f"[读取] 切换到 Other Details 读取生效/到期日期、采购帐户、成本中心...")
            self._goto_tab(form, "other")
            for attempt in range(3):  # 切页后内容可能还没加载出来，全空就等 2 秒重读
                snap.effective_date = str(erp.read_near(form, 120, 114) or "").strip()
                snap.due_date = str(erp.read_near(form, 400, 114) or "").strip()
                snap.purchase_account = str(erp.read_near(form, 850, 114) or "").strip()
                snap.cost_center = str(erp.read_near(form, 850, 170) or "").strip()
                if re.fullmatch(r"\d{15}", snap.cost_center) and not self._on_first_page(form):
                    # 2026-12-10 实测：页签已切到 Other Details，只是成本中心框命中点读空，read_near 退回扫到隐藏的第一页 VAT。
                    # 不是停在第一页 → 成本中心本次「没读出」，跳过核对（读空会被判不一致并自动改写、白存一次）
                    self.log("[读取] 成本中心位置读到的是隐藏的第一页 VAT，页签其实已切过去；成本中心本次跳过核对")
                    snap.cost_center = ""
                    if not getattr(expected, "cost_center_skip_reason", ""):
                        expected.cost_center_skip_reason = "成本中心框没读出（读到隐藏的 VAT 框），本次未核对"
                    if any((snap.effective_date, snap.due_date, snap.purchase_account)):
                        break
                    time.sleep(2.0)
                    continue
                if re.fullmatch(r"\d{15}", snap.cost_center):  # 读到供应商 VAT：其实还停在第一页（2026-12-04 实测 020301）
                    self.log("[读取] 读到的是第一页内容，重新切换到 Other Details（连点两次页签）")
                    # 2026-12-09 实测 020602/020606：页签点一次时 _other_details_active 已判「切过去了」，
                    # 实际内容没换（录票 select_form_tab 注释：第 2 次点击才真正生效），只点一次重试 3 轮都读到第一页。
                    self._goto_tab(form, "other")
                    time.sleep(1.0)
                    self._goto_tab(form, "other")
                    if attempt == 2:
                        raise RuntimeError("一直停在第一页，放弃本票不保存")
                    continue
                if any((snap.effective_date, snap.due_date, snap.purchase_account, snap.cost_center)):
                    break
                self.log(f"[读取] Other Details 4 项全为空，等 2 秒重读（第 {attempt + 1}/3 次）")
                time.sleep(2.0)

        # 供应商详情页：已通过或同批已核对过同一供应商 → 跳过不点铅笔。
        # 必须放在读完 Other Details 之后：打开过详情页，ERP 会在屏幕上把到期日期临时重算成「凭证日期 + 30 天」，
        # 先开详情页就会把本来对的到期日期误判成错（2026-12-04 实测 40 多张）
        self.pause_check()
        sc_upper = (expected.supplier_code or snap.supplier_code or "").upper()
        if "supplier_details" in done or (sc_upper and sc_upper in self._verified_suppliers):
            self.log(f"[记忆跳过] 供应商详情 ({sc_upper or '-'}) 已核对过，不再打开 Ledger Account")
        else:
            self.log(f"[读取] 打开 Create / Edit Ledger Account 读取供应商详情...")
            self._goto_tab(form, "purchase")  # 铅笔图标在第一页
            snap.supplier_details = self._read_supplier_details(form)

        # 读取商品明细（如 line_items 与 vat_and_total 均已通过则跳过）
        self.pause_check()
        if "line_items" in done and "vat_and_total" in done:
            self.log("[记忆跳过] 明细与 VAT/Total 均已核对通过，不再重读")
        else:
            self.log(f"[读取] 读取商品明细及底部 VAT / Total...")
            import os
            self.bridge.ensure_company_env()
            read_lines = getattr(erp, "read_lines_by_ai", None)
            if callable(read_lines):
                try:
                    raw_lines = read_lines(form, expected.invoice_no, expected=len(expected.lines) or None) or []
                    for idx, item in enumerate(raw_lines, start=1):
                        if isinstance(item, dict):
                            snap.lines.append(
                                LineItemData(
                                    row_no=idx,
                                    item_code=str(item.get("code") or item.get("item_code") or "").strip(),
                                    description=str(item.get("description") or "").strip(),
                                    unit=str(item.get("unit") or "").strip(),
                                    qty=str(item.get("qty") or item.get("quantity") or "").strip(),
                                    unit_price=str(item.get("unit_price") or "").strip(),
                                    discount=str(item.get("discount") or "0").strip(),
                                    amount=str(item.get("amount") or "").strip(),
                                    vat=str(item.get("vat") or "").strip(),
                                    total=str(item.get("total") or "").strip(),
                                )
                            )
                    self.log(f"[读取] ERP 商品明细已读出：{len(snap.lines)} 行")
                except Exception as exc:
                    self.log(f"[警告] 读取明细异常：{exc}")

            # 读取底部汇总栏 Amount / VAT / Total（与刚结束的读明细错开 2 秒，避免触发 Gemini 并发 429）
            try:
                time.sleep(2.0)
                r = form.rectangle()
                amt, vat, tot = read_erp_bottom_totals_from_screen((r.left, r.top, r.right, r.bottom), self.bridge)
                snap.amount_total = amt
                snap.vat_total = vat
                snap.grand_total = tot
                self.log(f"[读取] ERP 底部汇总：Amount={amt} | VAT={vat} | Total={tot}")
            except Exception as exc:
                self.log(f"[警告] 读取底部 VAT/Total 异常：{exc}")

        # 读取 Document Viewer PDF 附件（已核对通过则跳过，不再重复点开）
        self.pause_check()
        if "attachment" in done:
            self.log("[记忆跳过] PDF 附件已核对通过，不再打开 Document Viewer")
        else:
            self.log(f"[读取] 打开 Document Viewer 核对 PDF 附件发票号...")
            snap.attachment_present, snap.attachment_invoice_no = self._read_attachment_invoice_no(
                form, expected_invoice_no=expected.invoice_no
            )

        return snap

    def _check_form_voucher(self, voucher_no: str) -> None:
        """看图认左上角凭证号，不是这张票就放弃。只能在第一页用。

        凭证号框不是 EDIT 控件，erp_entry.read_voucher_no 在编辑表单上永远读空，原来的「打错票拦截」形同虚设
        （2026-12-04 实测；发布程序 2026-11-29 已改成同样做法）。
        """
        engine_fn = getattr(self._erp, "_ocr_engine", None)
        engine = engine_fn() if callable(engine_fn) else None
        if engine is None:
            return
        from PIL import ImageGrab

        for _ in range(10):
            img = ImageGrab.grab(bbox=(36, 98, 326, 128)).convert("RGB")
            img = img.resize((img.width * 2, img.height * 2))
            text = "".join(t.text or "" for t in engine.recognize(img, 1))
            m = re.search(r"PUR(\d{4})(\d{4,7})", re.sub(r"[^A-Z0-9]", "", text.upper()))
            if m:
                actual = f"PUR-{m.group(1)}-{m.group(2)}"
                if actual != voucher_no.upper():
                    raise RuntimeError(f"打开了错票（实际 {actual}，应为 {voucher_no}），放弃不保存")
                return
            time.sleep(2.0)
        raise RuntimeError("看不清表单上的凭证号，放弃本票不保存")

    def _goto_tab(self, form, name: str) -> None:
        """切到 purchase（第一页）或 other（第二页）；切不过去就报错，绝不在错误页面读写字段。"""
        erp = self._erp
        if name == "other":
            if not erp.select_form_tab(form, "Other Details"):
                raise RuntimeError("切换到 Other Details 页签失败，放弃本票不保存")
            time.sleep(0.6)
            return
        active_fn = getattr(erp, "_other_details_active", None)
        if not callable(active_fn):
            return
        for attempt in range(4):
            if not active_fn(form):
                return
            if self._on_first_page(form):
                # 2026-12-09 实测 020604/020611：点回第一页 4 次，「生效日期框可见」仍判停在 Other Details →
                # 白白放弃。两页控件都加载过后这个可见性判断不准；改看内容：(850,170) 读到 15 位 VAT = 已在第一页。
                self.log("[页签] 生效日期框仍报可见，但读到第一页的供应商 VAT，按已在第一页处理")
                return
            self.log(f"[页签] 表单停在 Other Details，点回第一页（第 {attempt + 1} 次）")
            erp.activate(form, maximize=True)
            time.sleep(0.4)
            erp.click(106, 51, 1.8)  # 发布程序实测坐标
            time.sleep(1.5)
        if active_fn(form) and not self._on_first_page(form):
            raise RuntimeError("切回 Purchase Details 页签失败，放弃本票不保存")

    def _on_first_page(self, form) -> bool:
        """(850,170) 在第一页是供应商 VAT（15 位数字），在 Other Details 是成本中心。

        只认「看得见」且盖住该点的 EDIT：read_near 命中点读空时会退回扫全部 EDIT（含隐藏页），
        在 Other Details 上也会读到藏着的第一页 VAT（2026-12-10 实测 020625/020626/020628 误判「停在第一页」）。
        """
        lister = getattr(self._erp, "_ledger_edits", None)
        if not callable(lister):
            return False
        try:
            for rect, child in lister(form):
                if not (rect.left <= 850 <= rect.right and rect.top <= 170 <= rect.bottom):
                    continue
                try:
                    if child.is_visible() and re.fullmatch(r"\d{15}", (child.window_text() or "").strip()):
                        return True
                except Exception:
                    continue
        except Exception:
            return False
        return False

    def _read_supplier_details(self, form) -> SupplierDetailsData:
        erp = self._erp
        details = SupplierDetailsData()
        try:
            erp.click(769, 110, wait=1.5)  # 供应商代码右侧铅笔图标
            ledger_win = erp.wait_for("Ledger Account", seconds=15.0)
            if ledger_win is None:
                dismiss_erp_popups(erp, self.log)
                return details
            raw = erp.read_ledger_values(ledger_win) or {}
            details = SupplierDetailsData(
                supplier_name_en=str(raw.get("supplier_name_en") or raw.get("account_head_name") or "").strip(),
                supplier_name_ar=str(raw.get("supplier_name_arabic") or raw.get("account_head_arabic") or "").strip(),
                supplier_vat=str(raw.get("supplier_vat") or "").strip(),
                other_id_type=str(raw.get("other_id_type") or "").strip(),
                supplier_other_id=str(raw.get("supplier_other_id") or "").strip(),
                street_en=str(raw.get("street_name") or "").strip(),
                street_ar=str(raw.get("street_name_arabic") or "").strip(),
                additional_address_en=str(raw.get("additional_address") or "").strip(),
                additional_address_ar=str(raw.get("additional_address_arabic") or "").strip(),
                building_number=str(raw.get("building_number") or "").strip(),
                city_en=str(raw.get("client_city") or "").strip(),
                city_ar=str(raw.get("client_city_arabic") or "").strip(),
                additional_number=str(raw.get("additional_number") or "").strip(),
                province_en=str(raw.get("province_state") or "").strip(),
                province_ar=str(raw.get("province_arabic") or "").strip(),
                postal_code=str(raw.get("postal_code") or "").strip(),
                district_en=str(raw.get("district_neighborhood") or "").strip(),
                district_ar=str(raw.get("neighborhood_arabic") or "").strip(),
                # Country Code 是 LookUpEdit 下拉，read_ledger_values 不返回；老供应商默认已填
                country_code=str(raw.get("country_code") or "Saudi Arabia").strip(),
            )
            if hasattr(erp, "_click_ledger_button"):
                erp._click_ledger_button(ledger_win, "Close")
                erp._wait_ledger_closed(seconds=20)
        except Exception as exc:
            self.log(f"[警告] 读取供应商详情异常：{exc}")
        return details

    def _read_attachment_invoice_no(self, form, expected_invoice_no: str = "") -> tuple[bool | None, str]:
        """点击底部 Attach → Attachments 打开 Document Viewer，支持向下滚动多页 PDF 找到发票页再读发票号，读完点 Close 返回表单。

        如果一打开就弹出选文件弹窗（Please select the PDF Document to Attach），
        必须立刻点击「取消/Cancel」关掉它，否则它会一直卡在屏幕上。
        """
        erp = self._erp
        try:
            erp.activate(form, maximize=True)
            time.sleep(0.5)
            # 先清掉任何已有残留的文件选择框
            _dismiss_file_picker_dialog(erp, self.log)

            # 复用 QuickDice-AI-Project 实测坐标：Attach (1163, 986) → Attachments (1100, 890)
            erp.click(1163, 986, wait=1.0)
            erp.click(1100, 890, wait=1.8)

            # 轮询 12 秒：一旦发现选文件弹窗立刻点取消（代表无附件）；若出现 Document Viewer 则继续核对
            viewer = None
            deadline = time.time() + 12.0
            while time.time() < deadline:
                if _dismiss_file_picker_dialog(erp, self.log):
                    # 弹出选文件框 = 无附件；顺手把可能同时打开的空 Document Viewer 也关掉
                    time.sleep(0.6)
                    v_empty = erp.find("Document Viewer")
                    if v_empty is not None:
                        erp.activate(v_empty, maximize=True)
                        close_btn = getattr(erp, "VIEWER_CLOSE", (535, 992))
                        erp.click(close_btn[0], close_btn[1], wait=0.8)
                    return False, ""
                viewer = erp.find("Document Viewer")
                if viewer is not None:
                    break
                time.sleep(0.5)

            if viewer is None:
                _dismiss_file_picker_dialog(erp, self.log)
                dismiss_erp_popups(erp, self.log)
                # 2026-12-07 实测：慢网下 12s 内 Document Viewer 没出来，原来当成「无附件」，
                # 020391/020424 因此去补传，ERP 却弹「A Document exists. replace?」——其实有附件。
                # 只有弹出选文件框才是真无附件；等不到窗口 = 状态未知，不补传
                self.log("[警告] 12s 内未等到 Document Viewer（也没弹选文件框），附件状态未知，本次不判无附件、不补传")
                return None, ""

            erp.activate(viewer, maximize=True)
            # 打开 Viewer 后再查一次有没有附带弹出的文件选择框，有就立刻点取消
            if _dismiss_file_picker_dialog(erp, self.log):
                close_btn = getattr(erp, "VIEWER_CLOSE", (535, 992))
                erp.click(close_btn[0], close_btn[1], wait=0.8)
                return False, ""

            # 慢网络下 Document Viewer 渲染 PDF 需要几秒，等 6 秒再截图读取
            time.sleep(6.0)
            # 截图前最后确认没有文件弹窗挡住
            if _dismiss_file_picker_dialog(erp, self.log):
                close_btn = getattr(erp, "VIEWER_CLOSE", (535, 992))
                erp.click(close_btn[0], close_btn[1], wait=0.8)
                return False, ""

            import ctypes
            import re
            from PIL import ImageGrab

            r = viewer.rectangle()
            bbox = (r.left, r.top, r.right, r.bottom)
            # 预览区中心点（用于聚焦与滚轮翻页，避开顶部工具栏和底部按钮）
            cx = (r.left + r.right) // 2
            cy = r.top + int((r.bottom - r.top) * 0.5)

            def _norm_inv(s: str) -> str:
                return re.sub(r"[^A-Z0-9]", "", (s or "").upper())

            def _preview_sig() -> bytes:
                im = ImageGrab.grab(bbox=(r.left + 40, r.top + 80, max(r.left + 100, r.right - 40), max(r.top + 140, r.bottom - 90)))
                return im.convert("L").resize((48, 48)).tobytes()

            def _scroll_viewer_down() -> None:
                user32 = ctypes.windll.user32
                user32.SetCursorPos(int(cx), int(cy))
                time.sleep(0.08)
                # 先滚动 6 格滚轮，再补按一次 PageDown 兼容不同 PDF 预览控件
                for _ in range(6):
                    user32.mouse_event(0x0800, 0, 0, -120, 0)
                    time.sleep(0.06)
                time.sleep(0.35)

            def _pagedown_viewer() -> None:
                user32 = ctypes.windll.user32
                user32.keybd_event(0x22, 0, 0, 0)  # VK_NEXT (PageDown)
                user32.keybd_event(0x22, 0, 2, 0)
                time.sleep(0.5)

            exp_norm = _norm_inv(expected_invoice_no)
            best_has_pdf = False
            best_inv_no = ""
            prev_sig: bytes | None = None
            max_scrolls = 5  # 首屏 + 最多向下滚 5 屏，覆盖前几页是付款申请表/审批单的多页 PDF

            for step in range(max_scrolls + 1):
                if step > 0:
                    # 首屏点击一次预览区获取焦点
                    if step == 1:
                        erp.click(cx, cy, wait=0.25)
                    _scroll_viewer_down()
                    cur_sig = _preview_sig()
                    if prev_sig is not None and cur_sig == prev_sig:
                        # 滚轮没动（可能控件只响应键盘），再试一次 PageDown
                        _pagedown_viewer()
                        cur_sig = _preview_sig()
                        if cur_sig == prev_sig:
                            self.log(f"[读取] Document Viewer 已滚动到 PDF 底部（第 {step} 屏无变化），停止翻页")
                            break
                    prev_sig = cur_sig
                    time.sleep(0.4)
                else:
                    prev_sig = _preview_sig()

                try:
                    shot_dir = Path(__file__).resolve().parents[2] / "output" / "screens"
                    shot_dir.mkdir(parents=True, exist_ok=True)
                    shot = ImageGrab.grab(bbox=bbox)
                    shot.save(shot_dir / "viewer-last.png")
                    # 按票号分开留证（原来每张都覆盖 viewer-last.png，事后没法回看）
                    tag = re.sub(r"[^0-9A-Za-z-]", "_", expected_invoice_no or "x")
                    keep = shot_dir / f"viewer-{tag}-{datetime.now():%m%d-%H%M%S}-{step}.png"
                    shot.save(keep)
                    if step == 0:
                        self.log(f"[读取] Document Viewer 截图：{keep}")
                except Exception:
                    pass

                has_pdf, inv_no, is_inv_page = read_attachment_page_from_screen(bbox, self.bridge)
                if has_pdf:
                    best_has_pdf = True
                if inv_no and (is_inv_page or not best_inv_no):
                    best_inv_no = inv_no

                if step == 0:
                    self.log(f"[读取] Document Viewer 首屏：has_pdf={has_pdf} | 发票页={is_inv_page} | 附件发票号={inv_no or '空'}")
                else:
                    self.log(f"[读取] Document Viewer 滚动第 {step} 屏：发票页={is_inv_page} | 附件发票号={inv_no or '空'}")

                if not has_pdf:
                    break
                # 已经匹配上目标发票号 → 立刻结束翻页
                if inv_no and exp_norm and _norm_inv(inv_no) == exp_norm:
                    break
                # 如果当前已是明确发票页且读出了发票号，且没有指定期望发票号 → 结束
                if is_inv_page and inv_no and not exp_norm:
                    break
                # 如果首屏就是非发票页（如付款申请表）或没读到发票号，或号对不上 → 继续往下滚找真正的发票页

            # 关闭 Document Viewer 返回表单
            close_btn = getattr(erp, "VIEWER_CLOSE", (535, 992))
            erp.click(close_btn[0], close_btn[1], wait=1.0)
            return best_has_pdf, best_inv_no
        except Exception as exc:
            _dismiss_file_picker_dialog(erp, self.log)
            # 2026-12-06 实测：Gemini 配额用完（http_429）时这里原来返回「无附件」，
            # 结果对本来有附件的 020391/020404/020424/020441 又去补传 PDF。读不出来 = 不确定，绝不当成无附件
            self.log(f"[警告] 检查 PDF 附件异常：{exc}（附件状态未知，本次不判无附件、不补传）")
            return None, ""

    def _apply_fixes(
        self,
        form,
        expected: InvoiceExpected,
        snapshot: ErpSnapshot,
        checks: list[CheckItem],
    ) -> tuple[list[CheckItem], list[str], int]:
        """对有差异且可自动修正的字段依次纠错，明细最多重试 3 次。

        cfg.fix_only 非空时为「限定修正」：只修列出的字段（成本中心 / 五个日期 / 附件），
        明细、供应商详情等一律不动，只记录差异（2026-12-02 用户批准的 44 张处理方案）。
        """
        actions: list[str] = []
        line_retries = 0
        by_key = {c.key: c for c in checks}
        only = set(getattr(self.cfg, "fix_only", None) or [])

        def allowed(key: str) -> bool:
            return not only or key in only

        done_st = (CheckStatus.MATCH, CheckStatus.FIXED, CheckStatus.SKIPPED)
        if only:
            self._fix_dates_and_cost_center(
                form, expected, by_key, only, actions, done_st,
                snapshot_dates={"effective_date": snapshot.effective_date, "due_date": snapshot.due_date},
            )
        else:
            # 2026-12-07 用户要求：成本中心没选 / 选错要修。原来完整检查只记差异不改，
            # 020469~020475 录成默认的 Common Overheads 一直没人改。只修成本中心，日期按原值保护（_confirm_other_dates）。
            cc = by_key.get("cost_center")
            if cc and cc.fixable and cc.status not in done_st and expected.cost_center:
                self._fix_dates_and_cost_center(
                    form, expected, by_key, {"cost_center"}, actions, done_st,
                    snapshot_dates={"effective_date": snapshot.effective_date, "due_date": snapshot.due_date},
                )
        # 0. 供应商代码：只改人工核定过的（2026-12-08：020234 / 020249 / 020250 挂的 L02355 / L02241
        #    是重复档案、已在 ERP 删掉，Register 里 Account Head 变空）。AI 读的供应商一律不改。
        sc_item = by_key.get("supplier_code")
        if (allowed("supplier_code") and sc_item and sc_item.fixable and sc_item.status not in done_st
                and getattr(expected, "supplier_overridden", False) and expected.supplier_code.strip()):
            want_code = expected.supplier_code.strip().upper()
            erp = self._erp
            self._goto_tab(form, "purchase")
            erp.activate(form, maximize=True)
            # 同录票第 7 步（R 实测）：粘贴后必须回车，否则 ERP 认为「未选择供应商」
            erp.set_field(form, 660, 114, want_code, "供应商代码")
            erp.keys.tap("enter", 0.4)
            time.sleep(1.0)
            erp.handle_dialogs("供应商代码后")
            got_code = ""
            for _ in range(10):
                got_code = str(erp.read_supplier_code(form) or "").strip().upper()
                if got_code == want_code:
                    break
                time.sleep(2.0)
            if got_code != want_code:
                sc_item.status = CheckStatus.NEEDS_MANUAL
                sc_item.detail += f"；改写后回读 {got_code!r}"
                raise RuntimeError(f"供应商代码改写后回读 {got_code!r}，不是 {want_code}，放弃本票不保存")
            sc_item.status, sc_item.fixed_value = CheckStatus.FIXED, want_code
            actions.append(f"供应商代码改为 {want_code}")
            self.log(f"[纠错] 供应商代码已改为 {want_code}（回读一致）")
            # 换供应商后 ERP 可能按付款条件重算到期日期（R-87），按标准答案查一遍
            date_note = self._verify_and_restore_other_dates(form, expected)
            if date_note:
                actions.append(date_note)

        # 1. 明细 / VAT 与 Total 纠错（允许在 Unit Price 与 Discount 中微调，最多重试 3 次）
        line_item = by_key.get("line_items")
        money_item = by_key.get("vat_and_total")
        need_line_fix = allowed("line_items") and self.cfg.auto_fix_lines and (
            (line_item and line_item.fixable and line_item.status not in done_st)
            or (money_item and money_item.fixable and money_item.status not in done_st)
        )
        if need_line_fix and not snapshot.lines and not self._erp_lines_really_empty(snapshot):
            need_line_fix = False
            self.log("[安全拦截] 明细读到 0 行，但 ERP 底部金额不是 0（或没读到），判为没读出来，不清空重传")
            for it in (line_item, money_item):
                if it and it.status not in done_st:
                    it.status = CheckStatus.NEEDS_MANUAL
                    it.detail += "；明细没读出来，未自动重传，请人工核对"
        if need_line_fix:
            tuned_lines, tune_note = tune_lines_for_vat_and_total(
                expected.lines,
                expected.vat_total,
                expected.grand_total,
            )
            if tune_note:
                self.log(f"[金额微调] {tune_note}")
                actions.append(tune_note)

            max_try = max(1, int(self.cfg.max_line_retries))
            success = False
            need_clear = len(snapshot.lines) > 0
            for attempt in range(1, max_try + 1):
                line_retries = attempt
                self.log(f"[明细纠错] 第 {attempt}/{max_try} 次尝试{'清空并' if need_clear else '直接'}重传明细（{'加微扰符号避撞号' if attempt > 1 else '原编码'}）...")
                if self._reupload_lines(form, expected, tuned_lines, attempt=attempt, clear_voucher=need_clear):
                    success = True
                    break
                # 第 1 次之后明细表已有刚传进去的错误行，下轮必须先清空再换 R-25 特殊符号 Code 重传
                need_clear = True
            if success:
                if line_item and line_item.fixable:
                    line_item.status = CheckStatus.FIXED
                    line_item.fixed_value = f"已重传 {len(tuned_lines)} 行明细"
                if money_item and money_item.fixable:
                    money_item.status = CheckStatus.FIXED
                    money_item.fixed_value = tune_note or "已对准票面 VAT 与 Total"
                actions.append(f"明细重传成功（第 {line_retries} 次）")
                # 用户规定：重传明细后必须切到第二页（Other Details）检查 Effective Date / Due Date 有没有被 ERP 重置，变了立刻改回
                date_note = self._verify_and_restore_other_dates(form, expected)
                if date_note:
                    actions.append(date_note)
            else:
                # 用户规定：重试最多三次，都失败则登记并保存返回
                if line_item and line_item.fixable:
                    line_item.status = CheckStatus.NEEDS_MANUAL
                    line_item.detail += f"；自动重传 {max_try} 次均失败，已登记"
                if money_item and money_item.fixable:
                    money_item.status = CheckStatus.NEEDS_MANUAL
                    money_item.detail += f"；自动重传 {max_try} 次均失败，已登记"
                actions.append(f"明细重传 {max_try} 次失败，已登记并保存返回")

        # 2. 供应商详情页补齐（沿用 QuickDice-AI-Project 规矩，先切回 Purchase Details 页签再点铅笔）
        sd_item = by_key.get("supplier_details")
        if allowed("supplier_details") and sd_item and sd_item.fixable and sd_item.status not in done_st:
            patches, vat_differs = compute_supplier_detail_patches(expected.supplier_details, snapshot.supplier_details)
            if patches and vat_differs:
                # 检查环节绝不按 VAT 不同去替换老档案（2026-12-08 实测事故）：检查应用自己 AI 读的 VAT
                # 会读错（14 位、错一位、读成别家 VAT），一替换就把整份档案改成别家公司，
                # 所有用这个代码的凭证都跟着错（L02332→Jotun、L02066→Saudi Binladin、L05510 VAT 被换成别家）。
                # R-76 只适用于录票新建时 ERP 报同名已存在的场景，不适用于这里。只登记，不写。
                sd_item.status = CheckStatus.NEEDS_MANUAL
                sd_item.detail += "；VAT 与老档案不同，检查环节不改供应商档案，请人工核对"
                self.log("[跳过] 供应商 VAT 与老档案不同：不写档案，登记人工核对")
                patches = {}
            if patches and hasattr(self._erp, "sync_supplier_fields"):
                try:
                    # 映射为 erp_entry.LEDGER_FIELDS 识别的键名
                    key_map = {
                        "supplier_name_en": "supplier_name_en",
                        "supplier_name_ar": "supplier_name_arabic",
                        "supplier_vat": "supplier_vat",
                        "supplier_other_id": "supplier_other_id",
                        "street_en": "street_name",
                        "street_ar": "street_name_arabic",
                        "additional_address_en": "additional_address",
                        "additional_address_ar": "additional_address_arabic",
                        "building_number": "building_number",
                        "city_en": "client_city",
                        "city_ar": "client_city_arabic",
                        "additional_number": "additional_number",
                        "province_en": "province_state",
                        "province_ar": "province_arabic",
                        "postal_code": "postal_code",
                        "district_en": "district_neighborhood",
                        "district_ar": "neighborhood_arabic",
                    }
                    mapped = {key_map[k]: v for k, v in patches.items() if k in key_map and v}
                    if mapped:
                        # 切回 Purchase Details 页签（铅笔图标在第一页）
                        self._goto_tab(form, "purchase")
                        self.log(f"[纠错] 正在补齐供应商详情字段：{list(mapped.keys())}")
                        self._erp.sync_supplier_fields(
                            form,
                            {"supplier_details": mapped, "supplier_vat": expected.supplier_vat},
                            replace_if_vat_differs=False,
                        )
                        sd_item.status = CheckStatus.FIXED
                        sd_item.fixed_value = f"已同步 {len(mapped)} 项供应商字段"
                        actions.append(f"供应商详情已更新 {len(mapped)} 项")
                except Exception as exc:
                    sd_item.status = CheckStatus.NEEDS_MANUAL
                    sd_item.detail += f"；自动更新失败({exc})"

        # 3. PDF 附件补传 / 替换（遵循 R-51 / R-68 / R-70）
        att_item = by_key.get("attachment")
        # 已确认补传成功的票（data/attachment-done.txt，每行一个凭证号）绝不再补，防止误读「无附件」导致重复上传
        done_file = Path(__file__).resolve().parents[2] / "data" / "attachment-done.txt"
        already_attached = set()
        if done_file.is_file():
            already_attached = {x.strip().upper() for x in done_file.read_text(encoding="utf-8").split() if x.strip()}
        if (expected.voucher_no or "").upper() in already_attached and att_item and att_item.status not in done_st:
            self.log(f"[纠错] {expected.voucher_no} 在已补附件清单里，不再补传（读到无附件按误读处理）")
        elif (
            allowed("attachment")
            and att_item and att_item.fixable and att_item.status not in done_st
            and (not only or att_item.actual in ("", "无附件"))  # 限定修正时只补「没有附件」的，不替换已有附件
            and expected.pdf_path and Path(expected.pdf_path).is_file()
        ):
            self.log(f"[纠错] 正在补传 PDF 附件：{Path(expected.pdf_path).name}")
            ok_att, att_msg = self._fix_attachment(form, expected.pdf_path)
            if ok_att:
                att_item.status = CheckStatus.FIXED
                att_item.fixed_value = att_msg
                actions.append(f"PDF 附件已补传并保存")
            elif att_msg.startswith(ATTACH_EXISTS) and att_item.actual == "无附件":
                # 判「无附件」是读错了：ERP 明说凭证已有附件，原附件保留，只是这次没读出发票号
                att_item.status = CheckStatus.SKIPPED
                att_item.actual = "有附件（未读出票号）"
                att_item.detail = f"{att_msg}；原附件保留，未核发票号，请复核"
                self.log(f"[纠错] {att_msg}，按「已有附件」记录，不算缺附件")
            else:
                att_item.status = CheckStatus.NEEDS_MANUAL
                att_item.detail += f"；自动补传失败({att_msg})"

        return checks, actions, line_retries

    @staticmethod
    def _backfill_dates_from_memory(snapshot: ErpSnapshot, done_checks) -> list[str]:
        """记忆跳过 Other Details 时，本次没读生效 / 到期日期 → 用记忆里「已通过 / 已修正」那项的 ERP 值补上。

        2026-12-06 实测：020404 / 020424 / 020441 记忆跳过了 Other Details，明细重传成功、日期复查也正常，
        保存前复核却因「没读到改动前的生效日期」整票放弃不保存。记忆项本身就是当时读到并核对通过的 ERP 值，
        可以当改动前的原值；记忆是「跳过」或读不出日期的仍留空（照旧放弃，宁可不存）。
        """
        from .comparator import _parse_date

        notes: list[str] = []
        for key, label in (("effective_date", "生效日期"), ("due_date", "到期日期")):
            if str(getattr(snapshot, key, "") or "").strip():
                continue
            mem = (done_checks or {}).get(key)
            if mem is None or mem.status not in (CheckStatus.MATCH, CheckStatus.FIXED):
                continue
            value = (mem.fixed_value if mem.status == CheckStatus.FIXED and mem.fixed_value else mem.actual) or ""
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", _parse_date(str(value))):
                continue
            setattr(snapshot, key, str(value))
            notes.append(f"{label}本次跳读，按记忆里核对通过的值 {value} 作为改动前原值")
        return notes

    @staticmethod
    def _erp_lines_really_empty(snapshot: ErpSnapshot) -> bool:
        """只有底部 Amount 明确读到 0，才算明细真的是空的。"""
        try:
            return float(str(snapshot.amount_total).replace(",", "").strip()) == 0.0
        except ValueError:
            return False

    # 表头三个日期框（Purchase Details 页，掩码 dd-MM-yyyy）与 Other Details 页字段坐标，
    # 均取自录票 erp_entry 实测值（1920×1080，DPI 125%，表单最大化）
    _HEADER_DATES = (("voucher_date", 400, 114, "凭证日期"), ("invoice_date", 400, 174, "发票日期"), ("supply_date", 400, 285, "供货日期"))
    _OTHER_DATES = (("effective_date", 170, 111, "生效日期"), ("due_date", 420, 111, "到期日期"))
    _COST_CENTER_XY = (900, 174)

    def _cost_center_code(self, name: str) -> str:
        """成本中心名称 → 代码（ERP 下拉按代码输入）。表里找不到就退回名称。"""
        from .expected import load_cost_centers

        target = (name or "").strip().casefold()
        for code, cc_name in load_cost_centers(self.cfg.reference_dir):
            if cc_name.strip().casefold() == target or code.strip().casefold() == target:
                return code.strip() or cc_name.strip()
        return name

    def _confirm_other_dates(self, form, targets: dict[str, str]) -> str:
        """改完字段、保存之前，确认生效 / 到期日期等于目标值；被 ERP 改动就写回，最后再读一遍。

        ERP 会把到期日期重算成「凭证日期 + 30 天」：改成本中心、改凭证日期都会触发（2026-12-02 实测）。
        读不到目标值、写回失败、最后复核不符，都抛错 → 整票放弃不保存。
        """
        from .comparator import _parse_date, _same_date

        erp = self._erp
        self._goto_tab(form, "other")
        want: dict[str, str] = {}
        for key, _x, _y, label in self._OTHER_DATES:
            iso = _parse_date(targets.get(key) or "")
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", iso):
                raise RuntimeError(f"没读到改动前的{label}，无法确认它有没有被 ERP 改掉，放弃本票不保存")
            want[key] = datetime.strptime(iso, "%Y-%m-%d").strftime("%d-%b-%Y")
        notes: list[str] = []
        for key, x, y, label in self._OTHER_DATES:
            cur = str(erp.read_date(form, x, y) or "").strip()
            if _same_date(want[key], cur):
                self.log(f"[日期复查] {label} 正常：{cur}")
                continue
            self.log(f"[日期复查] {label} 被 ERP 改成 {cur!r}，改回 {want[key]}")
            erp.set_date(form, x, y, want[key], want[key], f"复原{label}")
            notes.append(f"{label}已复原为{want[key]}")
        for key, x, y, label in self._OTHER_DATES:
            cur = str(erp.read_date(form, x, y) or "").strip()
            if not _same_date(want[key], cur):
                raise RuntimeError(f"{label}保存前复核不符（{cur!r}，应为 {want[key]}），放弃本票不保存")
        return "；".join(notes)

    def _fix_dates_and_cost_center(self, form, expected: InvoiceExpected, by_key, only: set, actions: list[str], done_st,
                                   snapshot_dates: dict[str, str] | None = None) -> None:
        """限定修正：表头日期、生效/到期日期、成本中心。每个字段写完立刻回读核对，不对就标需人工，绝不带错值保存。"""
        erp = self._erp
        changes_before = len(actions)

        # 2026-12-02 实测：020105 / 020195 读完附件后立刻切页签失败（推断附件查看器没关干净或表单不在前台）。
        # 动手前先关掉残留的 Document Viewer，把表单切回前台并最大化，等它稳住。
        for _ in range(3):
            if erp.find("Document Viewer") is None:
                break
            self.log("[纠错] 改字段前发现 Document Viewer 还开着，先关掉")
            erp.safe_close("Document Viewer")
            time.sleep(1.5)
        dismiss_erp_popups(erp, self.log)
        erp.activate(form, maximize=True)
        time.sleep(1.0)

        # 日期保险（2026-12-02 用户要求合并一次性修正时加）：标准答案的发票日期「月日」必须和文件名 =MMDD= 一致，
        # 否则可能是 AI 读错原发票，宁可不改、留人工，也不能把 ERP 里本来对的日期改错。
        dates_trusted = True
        fname = expected.filename or Path(expected.pdf_path or "").name
        m_file = re.search(r"=(\d{2})(\d{2})=", fname)
        m_inv = re.fullmatch(r"\d{4}-(\d{2})-(\d{2})", str(expected.invoice_date or "")[:10])
        if not m_file or not m_inv or m_file.groups() != m_inv.groups():
            dates_trusted = False
            if any(k in only for k, *_ in self._HEADER_DATES + self._OTHER_DATES):
                self.log(f"[日期保险] {expected.voucher_no} 标准答案发票日期 {expected.invoice_date or '空'} 与文件名「{fname[:40]}」的月日对不上，本票不改日期")

        def _need(key: str):
            item = by_key.get(key)
            if key.endswith("_date") and not dates_trusted:
                if item and item.status not in done_st and key in only:
                    item.status = CheckStatus.NEEDS_MANUAL
                    item.detail += "；标准答案日期与文件名月日不符，未自动修改"
                return None
            if key in only and item and item.fixable and item.status not in done_st and getattr(expected, key, ""):
                return item
            return None

        def _iso(key: str):
            return datetime.strptime(str(getattr(expected, key))[:10], "%Y-%m-%d")

        # 1. 表头三个日期（Purchase Details 页）：点框 → Ctrl+A → 粘 dd-MM-yyyy → 回读（同 erp_entry.verify_header_dates 补写法）
        header = [(k, x, y, lbl) for k, x, y, lbl in self._HEADER_DATES if _need(k)]
        if header:
            self._goto_tab(form, "purchase")
            for key, x, y, label in header:
                item = by_key[key]
                want = _iso(key)
                erp.activate(form, maximize=True)
                erp.click(x, y, 0.5)
                time.sleep(0.35)
                erp.handle_dialogs(label)
                erp.keys.chord("ctrl", "a")
                time.sleep(0.15)
                erp.paste(want.strftime("%d-%m-%Y"))
                erp.keys.chord("ctrl", "v", pause=0.2)
                time.sleep(1.2)
                erp.handle_dialogs(label)
                got = erp.read_date(form, x, y)
                if erp._same_date(got, want):
                    item.status, item.fixed_value = CheckStatus.FIXED, want.strftime("%d-%b-%Y")
                    actions.append(f"{label} 改为 {want:%d-%b-%Y}")
                    self.log(f"[纠错] {label} 已改为 {want:%d-%b-%Y}（回读 {got!r}）")
                else:
                    item.status = CheckStatus.NEEDS_MANUAL
                    item.detail += f"；改写后回读 {got!r} ≠ {want:%d-%b-%Y}"
                    raise RuntimeError(f"{label} 改写后回读不一致（{got!r}），放弃本票不保存")

        # 2. Other Details 页：生效 / 到期日期（dd-MMM-yyyy，erp_entry.set_date 自带回读）与成本中心
        other = [(k, x, y, lbl) for k, x, y, lbl in self._OTHER_DATES if _need(k)]
        cc_item = _need("cost_center")
        if other or cc_item:
            self._goto_tab(form, "other")
            for key, x, y, label in other:
                text = _iso(key).strftime("%d-%b-%Y")
                erp.set_date(form, x, y, text, text, label)  # 回读不一致会抛错 → 整票放弃不保存
                by_key[key].status, by_key[key].fixed_value = CheckStatus.FIXED, text
                actions.append(f"{label} 改为 {text}")
                self.log(f"[纠错] {label} 已改为 {text}")
            if cc_item:
                code = self._cost_center_code(expected.cost_center)
                x, y = self._COST_CENTER_XY
                erp.set_field(form, x, y, code, "成本中心", enter=True, strict=False)
                erp.handle_dialogs("成本中心")
                time.sleep(0.8)
                got = str(erp.read_near(form, 850, 170) or "").strip()
                want_name = expected.cost_center.strip()
                # 只比字母数字：ERP 成本中心名 'DURMA PP12 ...' 与台账 'DURMA PP 12 ...' 只差空格（实测 020472），
                # 核对环节 comparator 已按 _norm_alnum 判一致，回读必须用同一口径，否则改对了也放弃保存
                if (_norm_alnum(want_name) and _norm_alnum(want_name) in _norm_alnum(got)) or (
                    code and _norm_alnum(code) in _norm_alnum(got)
                ):
                    cc_item.status, cc_item.fixed_value = CheckStatus.FIXED, got
                    actions.append(f"成本中心改为 {want_name}")
                    self.log(f"[纠错] 成本中心已改为 {want_name}（回读 {got!r}）")
                else:
                    cc_item.status = CheckStatus.NEEDS_MANUAL
                    cc_item.detail += f"；改写后回读 {got!r}"
                    raise RuntimeError(f"成本中心改写后回读 {got!r}，不是 {want_name}，放弃本票不保存")

        # 3. 动过任何字段，保存前都要复核生效 / 到期日期。允许改的用标准答案，不允许改的必须保持改动前的原值
        if len(actions) > changes_before:
            before = snapshot_dates or {}
            note = self._confirm_other_dates(form, {
                key: str(getattr(expected, key)) if (key in only and dates_trusted and getattr(expected, key, "")) else before.get(key, "")
                for key, *_ in self._OTHER_DATES
            })
            if note:
                actions.append(note)

    def _click_attach_attachments(self) -> bool:
        """点底栏 Attach，等下拉菜单真的弹出，再点第一项 Attachments（同发布程序 _open_attachments_menu）。

        2026-12-02 实测：慢网络下菜单 8s 以上才弹出，原来点 Attach 后固定等 1s 就盲点 (1100,890) 落空，
        020057 补附件三次都「未见选文件框」。菜单 (998,870)-(1236,969)：第一项 Attachments，第二项绝不点。
        """
        import win32gui
        import win32process

        erp = self._erp

        def _wait_menu(seconds: float):
            pids_fn = getattr(erp, "erp_pids", None)
            deadline = time.time() + seconds
            while time.time() < deadline:
                pids = (pids_fn() if callable(pids_fn) else set()) or set()
                found: list[tuple[int, int, int, int]] = []

                def _cb(hwnd, _):
                    try:
                        if not win32gui.IsWindowVisible(hwnd) or (win32gui.GetWindowText(hwnd) or "").strip():
                            return True
                        if pids and win32process.GetWindowThreadProcessId(hwnd)[1] not in pids:
                            return True
                        l, t, r, b = win32gui.GetWindowRect(hwnd)
                        if 150 <= r - l <= 320 and 60 <= b - t <= 160:
                            found.append((l, t, r, b))
                    except Exception:
                        pass
                    return True

                win32gui.EnumWindows(_cb, None)
                if found:
                    return min(found, key=lambda x: (x[2] - x[0]) * (x[3] - x[1]))
                time.sleep(0.25)
            return None

        for attempt in range(2):
            erp.click(1163, 986, wait=0.3)
            menu = _wait_menu(10.0)
            if menu is not None:
                ml, mt, _mr, _mb = menu
                self.log(f"[纠错] Attach 菜单在 ({ml},{mt})，点第一项 Attachments ({ml + 100}, {mt + 22})")
                erp.click(ml + 100, mt + 22, wait=1.8)
                return True
            self.log("[纠错] 点 Attach 后 10s 未见下拉菜单，按 Esc 后再点一次")
            erp.keys.tap("esc", 0.5)
        return False

    def _image_pdf(self, pdf_path: str) -> str:
        """把 PDF 每页转成图片再存成同名 PDF（放输出目录，原件不动）。"""
        import pymupdf

        out_dir = self.cfg.resolved_output_dir() / "image-pdf"
        out_dir.mkdir(parents=True, exist_ok=True)
        with pymupdf.open(pdf_path) as src, pymupdf.open() as dst:
            for page in src:
                new = dst.new_page(width=page.rect.width, height=page.rect.height)
                new.insert_image(new.rect, stream=page.get_pixmap(dpi=200).tobytes("jpeg", jpg_quality=88))
            out = out_dir / Path(pdf_path).name
            dst.save(out, deflate=True)
        return str(out)

    def _fix_attachment(self, form, pdf_path: str, as_image: bool = False) -> tuple[bool, str]:
        """在 VAT Purchase Edit Form 上自动上传并保存原发票 PDF（R-51 / R-68 / R-70）。"""
        erp = self._erp
        try:
            erp.activate(form, maximize=True)
            time.sleep(0.5)
            self._click_attach_attachments()

            def _find_picker():
                for w in erp.windows():
                    try:
                        if w.class_name() != "#32770" or not w.is_visible():
                            continue
                        for c in w.descendants():
                            if c.class_name() == "Edit" and c.control_id() == 1148:
                                return w
                    except Exception:
                        continue
                return None

            dialog = None
            # 2026-12-02 实测慢网络：点中 Attachments 后 14s 仍没出选文件框就重点，最后 60s 总时限放弃（020164）。
            # 放宽：首次等 40s 再重点，总时限 180s。
            deadline = time.time() + 180.0
            next_reclick = time.time() + 40.0
            reclicks = 0
            clicked_attach_pdf = False
            while time.time() < deadline:
                dialog = _find_picker()
                if dialog is not None:
                    break
                if erp.find("Document Viewer") is not None:
                    if not clicked_attach_pdf:
                        # 已有旧附件或空 Viewer → 等 2 秒没弹选文件框就点 Attach PDF 唤出（R-68）
                        time.sleep(2.0)
                        dialog = _find_picker()
                        if dialog is not None:
                            break
                        self.log("[纠错] Document Viewer 已打开，点击 Attach PDF 唤出选文件框")
                        ok_btn = erp.click_attach_pdf() if hasattr(erp, "click_attach_pdf") else False
                        if not ok_btn:
                            erp.click(90, 992, wait=1.0)
                        clicked_attach_pdf = True
                elif reclicks < 3 and time.time() >= next_reclick:
                    # R-56：Attach 点击偶发被吞 → 清弹窗并重点 Attach → Attachments
                    reclicks += 1
                    self.log(f"[纠错] 未见选文件框，第 {reclicks} 次重点 Attach → Attachments")
                    dismiss_erp_popups(erp, self.log)
                    erp.activate(form, maximize=True)
                    time.sleep(0.5)
                    self._click_attach_attachments()
                    next_reclick = time.time() + 40.0
                time.sleep(0.5)

            if dialog is None:
                return False, "未等到 PDF 文件选择框"

            edit = open_btn = None
            for c in dialog.descendants():
                try:
                    if c.class_name() == "Edit" and c.control_id() == 1148:
                        edit = c
                    elif c.class_name() == "Button" and c.control_id() == 1:
                        open_btn = c
                except Exception:
                    continue
            if edit is None:
                return False, "文件框缺少路径输入框(1148)"

            edit.set_focus()
            time.sleep(0.25)
            erp.paste(pdf_path)
            erp.keys.chord("ctrl", "v", pause=0.2)
            time.sleep(0.3)
            if open_btn is not None:
                try:
                    open_btn.click_input()
                except Exception:
                    erp.keys.tap("enter", 0.5)
            else:
                erp.keys.tap("enter", 0.5)

            viewer = erp.wait_for("Document Viewer", 45.0)
            if viewer is None:
                return False, "选择文件后 Document Viewer 未出现"

            erp.activate(viewer, maximize=True)
            save_btn = getattr(erp, "VIEWER_SAVE_DOCUMENT", (235, 992))
            close_btn = getattr(erp, "VIEWER_CLOSE", (535, 992))
            self.log(f"[纠错] 点击 Document Viewer Save Document {save_btn}")
            erp.click(save_btn[0], save_btn[1], wait=1.5)

            # R-51 / R-70：鼠标停到 Close 上等成功弹窗或 Close 变黄，并防止 Viewer 自动最小化
            time.sleep(2.5)
            erp.keys.move(close_btn[0], close_btn[1], 0.2)
            saved_ok = False
            doc_existed = False
            erp_error = ""
            save_deadline = time.time() + 180.0
            while time.time() < save_deadline:
                if hasattr(erp, "restore_minimized") and erp.restore_minimized("Document Viewer"):
                    erp.keys.move(close_btn[0], close_btn[1], 0.2)
                texts = erp.drain_dialogs("补传附件") or []
                if texts:
                    self.log("[纠错] 补传时 ERP 弹窗原文：" + " | ".join(" ".join(str(t).split())[:160] for t in texts))
                low = [str(t).lower() for t in texts]
                if any("document exists" in t for t in low):
                    doc_existed = True
                # 2026-12-07 实测（020391 等）：替换时 ERP 报「Error Occured... 文件 Q:\VoucherScanned\... 正由另一进程使用」，
                # 原来不认这个报错，干等 180s 再换图片版又等 180s，最后报超时。ERP 已明确报错就立刻停
                err = next((str(t) for t in texts if any(k in str(t).lower() for k in _ATTACH_ERROR_MARKERS)), "")
                if err:
                    erp_error = " ".join(err.split())[:160]
                    self.log(f"[纠错] ERP 拒绝保存附件：{erp_error}")
                    break
                if any(("success" in t.lower()) or ("saved" in t.lower()) or ("بنجاح" in t) for t in texts):
                    saved_ok = True
                    self.log("[纠错] 已点掉附件保存成功弹窗")
                    break
                if hasattr(erp, "_close_is_yellow") and erp._close_is_yellow():
                    saved_ok = True
                    self.log("[纠错] Close 按钮已变黄，确认附件已保存")
                    break
                time.sleep(0.7)

            if not saved_ok:
                erp.click(close_btn[0], close_btn[1], wait=2.0)
                if doc_existed:
                    # ERP 自己说凭证已有附件：原附件还在，换图片版再传也只会再撞一次
                    return False, ATTACH_EXISTS + (f"，替换失败：{erp_error}" if erp_error else "，替换未成功")
                if erp_error:
                    return False, f"ERP 报错：{erp_error}"
                if not as_image:
                    # 有的电子 PDF（如 Odoo 导出的）ERP 预览是空白、点保存没反应：换成图片版就能存（2026-12-04 实测 020327）
                    self.log("[纠错] 附件一直没保存成功，改用图片版 PDF 再传一次")
                    return self._fix_attachment(form, self._image_pdf(pdf_path), as_image=True)
                return False, "等待附件保存成功超时（180s）"

            if hasattr(erp, "_wait_hover_yellow"):
                erp._wait_hover_yellow(close_btn[0], close_btn[1], seconds=20)
            erp.click(close_btn[0], close_btn[1], wait=1.2)
            return True, f"已补传并保存 {Path(pdf_path).name}"
        except Exception as exc:
            _dismiss_file_picker_dialog(erp, self.log)
            return False, f"{type(exc).__name__}: {exc}"

    def _verify_and_restore_other_dates(self, form, expected: InvoiceExpected) -> str:
        """重传明细后切到 Other Details 检查 Effective Date / Due Date 是否被 ERP 重置，若变了立刻按 dd-MMM-yyyy 改回。"""
        from datetime import datetime
        from .comparator import _same_date

        erp = self._erp
        if not expected.effective_date and not expected.due_date:
            return ""
        try:
            self.log("[日期复查] 明细重传后切到 Other Details 检查 Effective Date / Due Date 是否被重置...")
            self._goto_tab(form, "other")

            def _to_mmm(iso_str: str) -> str:
                try:
                    return datetime.strptime(iso_str[:10], "%Y-%m-%d").strftime("%d-%b-%Y")
                except Exception:
                    return iso_str

            fixed_notes: list[str] = []
            for label, coords, exp_iso in (
                ("Effective Date", (120, 114), expected.effective_date),
                ("Due Date", (400, 114), expected.due_date),
            ):
                if not exp_iso:
                    continue
                cur = str(erp.read_near(form, coords[0], coords[1]) or "").strip()
                if cur and _same_date(exp_iso, cur):
                    self.log(f"[日期复查] {label} 正常：{cur}")
                    continue
                want_mmm = _to_mmm(exp_iso)
                self.log(f"[日期复查] 检测到 {label} 被重置（当前={cur!r}，应为 {want_mmm}），正在改回...")
                set_date_fn = getattr(erp, "set_date", None)
                if callable(set_date_fn):
                    set_date_fn(form, coords[0], coords[1], want_mmm, want_mmm, f"复原{label}")
                else:
                    erp.set_field(form, coords[0], coords[1], want_mmm, f"复原{label}", verify=True)
                fixed_notes.append(f"{label}已复原为{want_mmm}")
            return "；".join(fixed_notes)
        except Exception as exc:
            self.log(f"[警告] 明细重传后复查第二页日期异常：{exc}")
            return "生效 / 到期日期复查失败，请人工核对"

    def _reupload_lines(
        self,
        form,
        expected: InvoiceExpected,
        lines: list[LineItemData],
        attempt: int = 1,
        clear_voucher: bool = True,
    ) -> bool:
        """按需清空明细并复用 erp_entry.rebuild_lines 重贴与上传，再核对是否传回目标行数。"""
        rebuild_fn = getattr(self._erp, "rebuild_lines", None)
        if not callable(rebuild_fn) or not lines:
            return False
        entry_lines = []
        import re
        v_digits = re.sub(r"\D+", "", expected.voucher_no or "")[-6:] or "000000"
        for idx, ln in enumerate(lines, start=1):
            code = (ln.item_code or "").strip()
            if len(code) > 20:
                code = code.split("/")[0].split()[0][:20]
            if not code:
                # 绝不能用 ITEM-001/002（ERP 物料主档已存在，会被强行替换成别的商品描述！）
                # 用凭证号后6位+行号生成不撞号的唯一码（≤20字符）
                code = f"QD{v_digits}-{idx:02d}"
            entry_lines.append({
                "code": code,
                "description": (ln.description or f"Item {idx}").replace("\n", " ").strip(),
                "uom": 1,
                "unit_price": str(ln.unit_price or "0"),
                "unit": (ln.unit or "PCS").strip(),
                "quantity": str(ln.qty or "1"),
                "stock_group": (ln.stock_group or "Material").strip(),
            })
        entry_dict = {
            "invoice_no": expected.invoice_no,
            "lines": entry_lines,
        }
        try:
            new_form = rebuild_fn(form, entry_dict, attempt=attempt, variant=(attempt > 1), clear_voucher=clear_voucher)
            if new_form is None:
                return False
            # 读回确认：不仅比行数，还要用 erp_entry.compare_lines 核对描述没被 ERP 主档替换
            import os
            self.bridge.ensure_company_env()
            read_lines = getattr(self._erp, "read_lines_by_ai", None)
            compare_fn = getattr(self._erp, "compare_lines", None)
            if callable(read_lines):
                got = read_lines(new_form, expected.invoice_no, expected=len(entry_lines))
                if not got or len(got) != len(entry_lines):
                    self.log(f"[明细纠错] 重传后行数不符：读到 {len(got or [])}/{len(entry_lines)} 行")
                    return False
                if callable(compare_fn):
                    probs = compare_fn(got, entry_lines)
                    renamed = []
                    for p in list(probs or []):
                        m = re.match(r"第(\d+)行 Description 被替换", str(p))
                        n = int(m.group(1)) if m else 0
                        if 0 < n <= len(got) and master_renamed(entry_lines[n - 1], got[n - 1]):
                            renamed.append(n)
                            probs.remove(p)
                    if renamed:
                        # 2026-12-07 实测：ERP 按物料主档换了描述，行本身（编码/数量/单价）是对的，再重传也躲不开
                        self.log(f"[明细纠错] 第 {'、'.join(map(str, renamed))} 行描述被 ERP 主档换名，"
                                 f"编码/数量/单价一致，按 A 方案照样保存、标需核对")
                    if probs:
                        self.log(f"[明细纠错] 重传后内容被替换或不一致：{'；'.join(probs[:3])}")
                        for p in probs[:8]:
                            m = re.match(r"第(\d+)行", str(p))
                            n = int(m.group(1)) if m else 0
                            if 0 < n <= len(got):
                                self.log(f"[明细纠错]    第 {n} 行：{line_facts(entry_lines[n - 1], got[n - 1])}")
                        return False
                self.log(f"[明细纠错] 重传成功并核对通过：{len(got)}/{len(entry_lines)} 行（描述与数量一致）")
                return True
            return True
        except Exception as exc:
            self.log(f"[明细纠错] 第 {attempt} 次重传异常：{type(exc).__name__}: {exc}")
            return False

    def _save_and_close(self, form, voucher_no: str) -> tuple[bool, str]:
        """保存凭证，返回 (是否已真正发出保存, 失败原因)。

        erp_entry 缺少 save_voucher 或 ERP 拒绝保存时返回 False，
        调用方据此把结果标为需人工处理，绝不报「已保存」。
        """
        save_fn = getattr(self._erp, "save_voucher", None)
        if not callable(save_fn):
            return False, "erp_entry 缺少 save_voucher，未能保存"
        try:
            texts = save_fn(form, voucher_no=voucher_no)
        except Exception as exc:
            return False, f"{type(exc).__name__}: {exc}"
        # 录票的等保存：以 ERP「更新成功」提示或表单关闭为准，没反应会重发 Ctrl+S（2026-12-03 通宵 Ctrl+S 全部没生效）
        wait_saved = getattr(self._erp, "wait_saved", None)
        if callable(wait_saved):
            if wait_saved(form, voucher_no, texts or (), timeout=300):
                self.log(f"[保存] {voucher_no} 保存完成")
                return True, ""
            return False, "已发保存，但 ERP 没有提示成功、表单也没关，无法确认是否保存，请人工核对"
        # 保存成功的判据 = 表单窗口消失（录票 CLAUDE.md 3.5：慢网络保存关窗 30~350s，给足 300s）
        if not callable(getattr(self._erp, "find", None)):
            return True, ""
        deadline = time.time() + 300
        while time.time() < deadline:
            dismiss_erp_popups(self._erp, self.log)
            if self._erp.find("VAT Purchase Edit Form") is None:
                self.log(f"[保存] {voucher_no} 表单已关闭，保存完成")
                return True, ""
            time.sleep(2.0)
        self.log(f"[保存] {voucher_no} 已发 Ctrl+S，但 300s 内表单没关闭，无法确认是否保存")
        return False, "已发保存，但 300 秒内表单没关闭，无法确认是否保存，请人工核对"

    def _close_without_save(self, form) -> bool:
        """点 Back 放弃表单（绝不发 WM_CLOSE，那会被 ERP 当成保存）。"""
        return discard_edit_form(self._erp, form, self.log)

    @staticmethod
    def _mark_unsaved(checks: list[CheckItem], actions: list[str], reason: str) -> None:
        """纠错已在表单上做了但没保存成功：已修正项改回需人工处理。"""
        for c in checks:
            if c.status == CheckStatus.FIXED:
                c.status = CheckStatus.NEEDS_MANUAL
                c.detail = (c.detail + "；" if c.detail else "") + f"已在表单修正但保存失败({reason})"
        actions.append(f"保存失败，修改未写入 ERP：{reason}")

    @staticmethod
    def _summarize_status(checks: list[CheckItem], actions: list[str]) -> str:
        bad = {CheckStatus.MISMATCH, CheckStatus.MISSING, CheckStatus.NEEDS_MANUAL}
        if any(c.status in bad for c in checks):
            return "需人工处理" if any(c.status == CheckStatus.NEEDS_MANUAL for c in checks) else "存在差异"
        if any(c.status == CheckStatus.LOCKED for c in checks):
            return "存在差异"
        if any(c.status == CheckStatus.FIXED for c in checks) or actions:
            return "已自动纠错"
        return "通过"


class _NoopCtx:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

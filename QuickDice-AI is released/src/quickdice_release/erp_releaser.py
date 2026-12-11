"""ERP 单票 9 项核对与自动发布（Post to Ledgers）执行器。

单模式严格执行流程：
1. 寻票并右键 Edit Invoice 打开 VAT Purchase Edit Form，强校验左上角 Purchase Voucher No。
2. 先检查底栏按钮（Update / Save & Close / Verify / Approve）是否已呈灰色：
   - 已变灰 = 之前已发布 → 标记「已发布(跳过)」，直接点右上角 X 关闭发票页。
3. 只读采集 9 项：
   - 第一页 Purchase Details（4 项）：Supplier Invoice No / Voucher Date / Invoice Date / Supply Date
   - 第二页 Other Details（4 项）：Effective Date / Due Date / Purchase Account / Cost Center Account
   - 附件 Document Viewer（1 项）：是否存在 PDF 且发票号一致（弹出选文件框立即点取消判缺失）
4. 逐项比对：
   - 有任意 1 项不通过 → 不发布、不改任何数据，点 Back 退出并登记为「核对不通过-未发布」。
   - 9 项全部通过 → 点底栏 Post to Ledgers → 依次点掉确认/成功弹窗
     （Voucher is not Verified 点 是(Y)/Yes → Approval Successful 点 确定/OK → Purchase Bill Posted Successfully 点 确定/OK）
     → 确认底栏按钮变灰 → 直接点击发票页右上角 X 关闭。
"""
from __future__ import annotations
from .winutil import window_text as _safe_text

import ctypes
from datetime import datetime
from pathlib import Path
import re
import time
from typing import Callable

from .ai_reader import read_attachment_page_from_screen
from .bridge import QuickDiceBridge
from .comparator import all_checks_passed, compare_release_invoice
from .config import ReleaseConfig
from .erp_locator import ErpVoucherLocator, _wait_context_menu
from .expected import normalize_date_iso, recheck_swapped_dates
from .models import CheckItem, CheckStatus, ErpSnapshot, InvoiceExpected, ReleaseResult
from .network_guard import close_document_viewer, dismiss_erp_popups

# 1920x1080 比例基线（运行时优先用 UIA 找控件，找不到再用窗口矩形按比例换算）
POST_TO_LEDGERS_X_RATIO = 0.535  # 约 x=1027 / 1920
BOTTOM_BAR_Y_OFFSET = 22         # 变灰像素检测用：距窗口底边约 22px（实测 4/4 判灰正确，不动）
# 点击 Post to Ledgers 用按钮中心：UIA 实测按钮 y=969~1019（窗口底边 1030），中心约 994 → 偏移 36。
# 2026-11-29 实测点 y=1008（偏移 22）33 秒无弹窗，靠补发 Alt+L 才触发。
POST_BUTTON_Y_OFFSET = 36
# 表单最大化时第一页「Purchase Details」页签中心（Other Details 是 (249,51)，截图量得 Purchase Details 在 x≈40~180）
PURCHASE_DETAILS_TAB = (106, 51)
LOCK_CHECK_ICON_X_RATIOS = (
    0.105,  # Save & Close 绿色圆图标
    0.235,  # Add New Item/Service 绿色加号图标
    0.395,  # Verify 绿色图标
    0.445,  # Approve 绿色勾选图标
)


FORM_LOAD_TIMEOUT = 120.0  # 表单窗口出现后等内容加载完（票号可读）的上限
NON_TARGET_MONTH_MARK = "ERP凭证非目标月份"  # 批处理看到这个标记就整批暂停
POST_DIALOG_GRACE_SECONDS = 90.0  # Alt+L 后等第一个确认弹窗的时间（实测最慢 42s），超时才兜底点按钮


def _send_alt_l() -> None:
    """发 Alt+L（erp_entry.keys 没有 alt 键名，直接用系统按键码：VK_MENU=0x12，L=0x4C）。"""
    user32 = ctypes.windll.user32
    user32.keybd_event(0x12, 0, 0, 0)
    time.sleep(0.05)
    user32.keybd_event(0x4C, 0, 0, 0)
    time.sleep(0.05)
    user32.keybd_event(0x4C, 0, 2, 0)
    time.sleep(0.05)
    user32.keybd_event(0x12, 0, 2, 0)
    time.sleep(0.3)


def _last_gate(erp) -> None:
    """过账前手动过一次共用键鼠闸门（QuickDice-AI-Project/scripts/keys.py，2026-12-06）：
    用户点了终止就在这里抛 StopRequested，绝不发 Alt+L；过了这一步就设 _post_clicked，闸门不再打断。"""
    keys_mod = getattr(erp, "keys", None)
    gate = getattr(keys_mod, "gate", None)
    if callable(gate):
        gate()


def classify_post_dialog(title: str, body: str) -> str:
    """根据弹窗标题和内容分类发布过程中的弹窗。

    返回：
    - "confirm_close_app": Close the application? 危险弹窗（只能点 Cancel）
    - "verify_and_approve": Voucher is not Verified（点 是/Yes）
    - "approval_success": Approval Successful（点 确定/OK）
    - "posted_success": Purchase Bill Posted Successfully（点 确定/OK）
    - "posted_already": Purchase Bill Posted Already（点 确定/OK，按已过账处理，仍以底栏变灰为准）
    - "error": 错误/失败提示（点 确定/OK 并中止发布）
    - "unknown": 其他弹窗
    """
    combined = f"{title or ''} {body or ''}".lower()
    if "close the application" in combined:
        return "confirm_close_app"
    if "not verified" in combined or "verify and approve" in combined or "not approved" in combined:
        return "verify_and_approve"
    if "approval successful" in combined or "has been approved" in combined or "verified successfully" in combined:
        return "approval_success"
    if "posted successfully" in combined or "posted to the accounting books" in combined or "posted to ledger" in combined:
        return "posted_success"
    # 「Purchase Bill Posted Already.」= 本票已过账（2026-11-30 实测：Alt+L 已过账但 90s 内没看到弹窗，兜底再点 Post 时出现）
    if "posted already" in combined or "already posted" in combined:
        return "posted_already"
    # Register 列表后台刷新失败：与发布无关，点确定继续等发布弹窗（2026-11-30 实测出现在 Approval 与 Posted 之间，过账照样成功；
    # QuickDice-AI-Project 也把它列为「可忽略但要留痕」）
    if "error on retrieving" in combined:
        return "ignorable"
    if any(k in combined for k in ("error", "failed", "cannot", "invalid", "locked", "unable", "exception", "错误", "失败")):
        return "error"
    return "unknown"


def _dismiss_file_picker_dialog(erp, log_fn: Callable[[str], None] | None = None) -> bool:
    """检测并取消「Please select the PDF Document to Attach」文件选择弹窗。"""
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


def is_form_already_released(form) -> tuple[bool, str]:
    """判断 VAT Purchase Edit Form 底栏多个按钮是否已呈现灰色（代表已发布/已过账）。

    双重检测：
    1. 优先用 UIA 检查 Update / Save & Close / Verify / Approve 的 is_enabled 状态；
    2. 若 DevExpress 自绘底栏不暴露逐按钮 UIA 状态，再用像素检测底栏 4 个绿色图标是否全部变灰。
    """
    target_names = {"update", "save & close", "verify", "approve", "add new item/service"}
    disabled_hits: list[str] = []
    enabled_hits: list[str] = []

    handle = getattr(form, "handle", None)
    if isinstance(handle, int) and handle:
        # 真窗口：直接 Win32 枚举子窗口 + 不发消息读文字（提速：pywinauto descendants 逐个跨进程读文字，
        # 编辑表单一次要数秒，每票至少调 2 次；且 2026-11-30 统计 173 次判断全部由下面的像素检测得出）
        try:
            import win32gui

            kids: list[int] = []
            win32gui.EnumChildWindows(handle, lambda c, acc: acc.append(c), kids)
            user32 = ctypes.windll.user32
            for c in kids:
                txt = _safe_text(c).strip()
                if txt.lower() in target_names:
                    (enabled_hits if user32.IsWindowEnabled(c) else disabled_hits).append(txt)
        except Exception:
            pass
    else:
        try:
            for child in form.descendants():
                try:
                    txt = (child.window_text() or "").strip()
                    low = txt.lower()
                    if low in target_names:
                        if child.is_enabled():
                            enabled_hits.append(txt)
                        else:
                            disabled_hits.append(txt)
                except Exception:
                    continue
        except Exception:
            pass

    if len(disabled_hits) >= 2 and "save & close" in {x.lower() for x in disabled_hits}:
        return True, f"底栏按钮已禁用({', '.join(disabled_hits)})"
    if len(enabled_hits) >= 2 and "save & close" in {x.lower() for x in enabled_hits}:
        return False, ""

    # 兜底：像素检测底栏 4 个彩色按钮图标是否已全变灰（无明显绿色高饱和像素）
    try:
        from PIL import ImageGrab

        r = form.rectangle()
        w = r.right - r.left
        h = r.bottom - r.top
        if w < 600 or h < 400:
            return False, ""
        y_center = r.bottom - BOTTOM_BAR_Y_OFFSET
        grey_count = 0
        for ratio in LOCK_CHECK_ICON_X_RATIOS:
            cx = int(r.left + w * ratio)
            patch = ImageGrab.grab(bbox=(cx - 22, y_center - 14, cx + 22, y_center + 14)).convert("RGB")
            px = patch.load()
            colorful = 0
            for yy in range(0, patch.height, 2):
                for xx in range(0, patch.width, 2):
                    rr, gg, bb = px[xx, yy]
                    # 绿/青/鲜艳像素（未变灰时的特征）
                    if (gg - rr) >= 25 or (gg - bb) >= 25 or (max(rr, gg, bb) - min(rr, gg, bb)) >= 55:
                        colorful += 1
            if colorful < 8:
                grey_count += 1
        if grey_count >= 3:
            return True, f"底栏 {grey_count}/4 个操作按钮图标已呈灰色"
    except Exception:
        pass
    return False, ""


class ErpReleaser:
    """协调单张与批量发票的 9 项发布前核对与 Post to Ledgers 发布。"""

    def __init__(
        self,
        cfg: ReleaseConfig,
        bridge: QuickDiceBridge,
        log_fn: Callable[[str], None] | None = None,
        stop_check: Callable[[], bool] | None = None,
        pause_check: Callable[[], None] | None = None,
        erp_override=None,
    ):
        self.cfg = cfg
        self.bridge = bridge
        self.log = log_fn or (lambda msg: None)
        self.stop_check = stop_check or (lambda: False)
        self.pause_check = pause_check or (lambda: None)
        self._erp = erp_override if erp_override is not None else bridge.import_module("erp_entry")
        self._locator: ErpVoucherLocator | None = None
        self._post_clicked = False
        self._send_post_hotkey: Callable[[], None] = _send_alt_l  # 测试可替换，避免往真桌面发按键
        self._attempt = 1
        self._max_attempts = 1
        self._attach_note = ""

    def _get_locator(self) -> ErpVoucherLocator:
        if self._locator is None:
            self._locator = ErpVoucherLocator(
                self._erp,
                max_refresh_retries=self.cfg.max_refresh_retries,
                log_fn=self.log,
                bridge=self.bridge,
                output_dir=self.cfg.resolved_output_dir(),
                erp_user_id=self.cfg.erp_user_id,
                erp_password=self.cfg.erp_password,
            )
        return self._locator

    def release_one(self, expected: InvoiceExpected, max_attempts: int = 2) -> ReleaseResult:
        """对单张发票执行 9 项核对，全过则 Post to Ledgers 发布并点右上角 X 关闭。

        核对途中弹出「未经处理的异常」框 = 本票加载失败、读到的内容无效：已 Back 放弃本单，整票重开再核对。
        """
        self._max_attempts = max_attempts
        if recheck_swapped_dates(expected, self.cfg):
            self.log(f"[日期纠正] {expected.voucher_no} 票面日期日月读反，按文件名改为发票日期 {expected.invoice_date}")
        for attempt in range(1, max_attempts + 1):
            self._attempt = attempt
            try:
                return self._release_once(expected)
            except _FormBroken as exc:
                self.log(f"[重开] {expected.voucher_no}：{exc}（第 {attempt}/{max_attempts} 次）")
                if self._erp is not None and hasattr(self._erp, "FORM_RELOAD"):
                    self._erp.FORM_RELOAD = False
        return ReleaseResult(
            voucher_no=expected.voucher_no,
            invoice_no=expected.invoice_no,
            pdf_path=expected.pdf_path,
            overall_status="失败",
            error=f"连续 {max_attempts} 次核对途中弹未经处理的异常框（表单加载失败），已放弃本票，未发布",
            checked_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        )

    def _read_form_voucher_ocr(self, form) -> str:
        """OCR 读表单左上角 Purchase Voucher No（橙色框，实测 (38,100)-(322,126)）。读不到返回空串。

        erp_entry.read_voucher_no 在编辑表单上读不到（这个框不是 EDIT 控件），原来的「打错票拦截」形同虚设。
        2026-11-29 实测：发布后表单没真正关掉，后面 4 张都把同一张已发布表单误判成「已发布(跳过)」。
        """
        engine_fn = getattr(self._erp, "_ocr_engine", None)
        engine = engine_fn() if callable(engine_fn) else None
        if engine is None:
            return ""
        # 表单窗口 2~3 秒就出来，但内容要过一阵才加载完（加载中票号框是空的、底栏按钮全灰，会被误判成已发布）。
        # 一直等到票号出现（= 加载完成），最多 FORM_LOAD_TIMEOUT 秒；期间照常清弹窗，弹过异常框就放弃重开。
        try:
            from PIL import ImageGrab

            deadline = time.time() + FORM_LOAD_TIMEOUT
            t0 = time.time()
            while time.time() < deadline:
                img = ImageGrab.grab(bbox=(36, 98, 326, 128)).convert("RGB")
                img = img.resize((img.width * 2, img.height * 2))
                text = " ".join(t.text or "" for t in engine.recognize(img, 1))
                flat = re.sub(r"[^A-Z0-9]", "", text.upper())
                m = re.search(r"PUR(\d{4})(\d{4,7})", flat)
                if m:
                    self.log(f"[核对票号] 表单加载完成（{time.time() - t0:.0f}s），读到凭证号 PUR-{m.group(1)}-{m.group(2)}")
                    return f"PUR-{m.group(1)}-{m.group(2)}"
                dismiss_erp_popups(self._erp, self.log)
                if getattr(self._erp, "FORM_RELOAD", False):
                    raise _FormBroken("等表单加载时弹出未经处理的异常框")
                time.sleep(2.0)
        except _FormBroken:
            raise
        except Exception as exc:
            self.log(f"[核对票号] OCR 读取异常：{exc}")
        return ""

    def _check_form_not_broken(self, stage: str) -> None:
        dismiss_erp_popups(self._erp, self.log)
        if getattr(self._erp, "FORM_RELOAD", False):
            raise _FormBroken(f"{stage}时弹过未经处理的异常框，本票表单加载失败，已放弃本单准备重开")

    def _release_once(self, expected: InvoiceExpected) -> ReleaseResult:
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self._post_clicked = False
        self._attach_note = ""

        if not expected.voucher_no:
            return ReleaseResult(
                voucher_no="",
                invoice_no=expected.invoice_no,
                pdf_path=expected.pdf_path,
                overall_status="失败",
                error="文件名未解析出 ERP 凭证号（PUR-... 或后缀数字），无法寻票",
                checked_at=now_str,
            )

        if self._erp is None:
            return ReleaseResult(
                voucher_no=expected.voucher_no,
                invoice_no=expected.invoice_no,
                pdf_path=expected.pdf_path,
                overall_status="失败",
                error="未能加载 QuickDice-AI-Project 的 erp_entry 模块，请检查复用项目路径",
                checked_at=now_str,
            )

        self.pause_check()
        if self.stop_check():
            return ReleaseResult(
                voucher_no=expected.voucher_no,
                invoice_no=expected.invoice_no,
                pdf_path=expected.pdf_path,
                overall_status="失败",
                error="用户已终止任务",
                checked_at=now_str,
            )

        input_mod = self.bridge.import_module("quickdice.erp.input_method")
        guard_ctx = input_mod.InputGuard() if (input_mod and hasattr(input_mod, "InputGuard")) else _NoopCtx()

        with guard_ctx:
            # 开工前清场
            _dismiss_file_picker_dialog(self._erp, self.log)
            try:
                leftover_viewer = self._erp.find("Document Viewer")
                if leftover_viewer is not None:
                    self.log("[清场] 检测到残留 Document Viewer，发关闭消息关掉")
                    close_document_viewer(self._erp, leftover_viewer, self.log)
            except Exception as exc:
                self.log(f"[清场] 清理残留 Document Viewer 忽略异常：{exc}")
            _dismiss_file_picker_dialog(self._erp, self.log)

            locator = self._get_locator()
            if self.cfg.minimize_ribbon or self.cfg.widen_voucher_col:
                try:
                    reg = self._erp.find("VAT Purchase Register")
                    if reg is not None:
                        self._erp.activate(reg, maximize=True)
                        locator.prepare_register_view(
                            minimize_ribbon=self.cfg.minimize_ribbon,
                            widen_voucher_col=self.cfg.widen_voucher_col,
                        )
                except Exception:
                    pass

            loc = locator.open_voucher(expected.voucher_no)
            if not loc.ok or loc.form_window is None:
                return ReleaseResult(
                    voucher_no=expected.voucher_no,
                    invoice_no=expected.invoice_no,
                    pdf_path=expected.pdf_path,
                    overall_status="失败",
                    error=loc.message,
                    checked_at=now_str,
                )

            form = loc.form_window
            actions: list[str] = []
            try:
                # 强校验：确认打开的是目标凭证号，绝不对错单发布
                actual_vno = str(self._erp.read_voucher_no(form) or "").strip().upper()
                if actual_vno and actual_vno != expected.voucher_no.upper():
                    self.log(f"[拦截] 打开了错票！期望 {expected.voucher_no}，实际 {actual_vno}，立刻 Back 退出")
                    self._close_without_save(form)
                    return ReleaseResult(
                        voucher_no=expected.voucher_no,
                        invoice_no=expected.invoice_no,
                        pdf_path=expected.pdf_path,
                        overall_status="失败",
                        error=f"ERP 打开了错误凭证（实际 {actual_vno} ≠ 期望 {expected.voucher_no}），已安全退出",
                        checked_at=now_str,
                    )

                # 空白/加载失败的表单底栏按钮也是彩色的，必须先排除异常框再判断发布状态
                self._check_form_not_broken("打开表单")

                # 强校验：OCR 读表单上的凭证号，必须就是这张票，否则绝不判断发布状态、绝不读字段、绝不发布
                self._erp.activate(form, maximize=True)
                time.sleep(0.5)
                form_vno = self._read_form_voucher_ocr(form)
                if form_vno != expected.voucher_no.upper():
                    self.log(f"[核对票号] 表单上的凭证号={form_vno or '读不到'}，期望 {expected.voucher_no}，不是这张票，Back 放弃后重开")
                    # 由下面 except _FormBroken 统一 Back 放弃
                    raise _FormBroken(f"打开的表单凭证号 {form_vno or '读不到'} ≠ {expected.voucher_no}")
                self.log(f"[核对票号] 表单凭证号 {form_vno} 与本票一致")

                # 先检查是否已经发布过（底栏多个按钮呈灰色）
                already, note = is_form_already_released(form)
                if already:
                    self.log(f"[已发布跳过] {expected.voucher_no}：{note}，直接点右上角 X 关闭")
                    self._close_form_by_x(form)
                    return ReleaseResult(
                        voucher_no=expected.voucher_no,
                        invoice_no=expected.invoice_no,
                        pdf_path=expected.pdf_path,
                        overall_status="已发布(跳过)",
                        checks=[
                            CheckItem(
                                "release_state",
                                "发布状态",
                                "未发布",
                                "已发布",
                                CheckStatus.ALREADY_RELEASED,
                                note,
                            )
                        ],
                        actions_taken=[f"检测到已发布({note})，跳过并点右上角 X 关闭"],
                        released=True,
                        already_released=True,
                        checked_at=now_str,
                    )

                # 采集 9 项并核对
                snapshot = self._read_erp_snapshot(form, expected)
                self._check_form_not_broken("读取 9 项")

                # ERP 里这张凭证的日期晚于目标月份（如刚录入、尚未确认的 11 月票）→ 绝不发布，整批暂停。
                # 早于目标月份（8/9 月）不暂停，照常走 9 项核对：对不上就跳过并写进报告。
                month = (self.cfg.target_month or "").strip()
                erp_vdate = normalize_date_iso(snapshot.voucher_date)
                if (month and re.fullmatch(r"\d{4}-\d{2}", month) and erp_vdate
                        and re.fullmatch(r"\d{4}-\d{2}-\d{2}", erp_vdate) and erp_vdate[:7] > month):
                    self.log(f"[非目标月份] {expected.voucher_no} ERP 凭证日期 {snapshot.voucher_date} 晚于 {month}，不发布，Back 退出并暂停整批")
                    self._close_without_save(form)
                    return ReleaseResult(
                        voucher_no=expected.voucher_no,
                        invoice_no=expected.invoice_no,
                        pdf_path=expected.pdf_path,
                        overall_status="核对不通过-未发布",
                        actions_taken=["ERP 凭证日期不在目标月份，未发布，已 Back 退出"],
                        released=False,
                        error=f"{NON_TARGET_MONTH_MARK}：ERP 凭证日期 {snapshot.voucher_date} 晚于 {month}（可能是刚录入未确认的票）",
                        checked_at=now_str,
                    )
                checks = compare_release_invoice(expected, snapshot)
                if self._attach_note:
                    for c in checks:
                        if c.key == "attachment" and c.status in (CheckStatus.MISMATCH, CheckStatus.MISSING):
                            c.detail = self._attach_note

                if not all_checks_passed(checks):
                    bad_labels = [c.label for c in checks if c.status in (CheckStatus.MISMATCH, CheckStatus.MISSING)]
                    self.log(f"[拦截不发布] {expected.voucher_no} 有 {len(bad_labels)} 项不通过：{', '.join(bad_labels)} → 点 Back 退出")
                    self._close_without_save(form)
                    return ReleaseResult(
                        voucher_no=expected.voucher_no,
                        invoice_no=expected.invoice_no,
                        pdf_path=expected.pdf_path,
                        overall_status="核对不通过-未发布",
                        checks=checks,
                        actions_taken=["核对不通过，未执行发布，已 Back 退出"],
                        released=False,
                        checked_at=now_str,
                    )

                # 9 项全部通过 → 执行第 3 步：点击 Post to Ledgers 并处理确认弹窗
                self.log(f"[核对通过] {expected.voucher_no} 全部 9 项通过，开始执行 Post to Ledgers 发布...")
                ok_post, post_actions, post_err = self._post_to_ledgers(form, expected.voucher_no)
                actions.extend(post_actions)
                if ok_post:
                    self.log(f"[发布成功] {expected.voucher_no} 已成功过账发布，点击右上角 X 关闭发票页")
                    self._close_form_by_x(form)
                    actions.append("点击右上角 X 关闭发票页")
                    return ReleaseResult(
                        voucher_no=expected.voucher_no,
                        invoice_no=expected.invoice_no,
                        pdf_path=expected.pdf_path,
                        overall_status="已发布",
                        checks=checks,
                        actions_taken=actions,
                        released=True,
                        checked_at=now_str,
                    )
                else:
                    # 不点 Back：Back 清弹窗会顺手点「是」完成过账，状态就对不上了。保留现场交给人工核对
                    self.log(f"[发布异常] {expected.voucher_no}：{post_err}，保留现场不点 Back，请人工核对")
                    return ReleaseResult(
                        voucher_no=expected.voucher_no,
                        invoice_no=expected.invoice_no,
                        pdf_path=expected.pdf_path,
                        overall_status="发布异常",
                        checks=checks,
                        actions_taken=actions,
                        released=False,
                        error=post_err,
                        checked_at=now_str,
                    )
            except _FormBroken:
                self._close_without_save(form)
                raise
            except Exception as exc:
                self.log(f"[异常] {expected.voucher_no} 处理出错：{exc}")
                if self._post_clicked:
                    # 已点过 Post to Ledgers：绝不点 Back（Back 清弹窗会顺手点「是」完成过账，结果却记成失败）
                    self.log(f"[发布异常] {expected.voucher_no} 点过 Post to Ledgers 后出错，保留现场不点 Back，请人工核对")
                    return ReleaseResult(
                        voucher_no=expected.voucher_no,
                        invoice_no=expected.invoice_no,
                        pdf_path=expected.pdf_path,
                        overall_status="发布异常",
                        actions_taken=actions,
                        released=False,
                        error=f"点过 Post to Ledgers 后出错（{type(exc).__name__}: {exc}），已保留现场，请人工核对是否已过账",
                        checked_at=now_str,
                    )
                try:
                    self._close_without_save(form)
                except Exception:
                    pass
                return ReleaseResult(
                    voucher_no=expected.voucher_no,
                    invoice_no=expected.invoice_no,
                    pdf_path=expected.pdf_path,
                    overall_status="失败",
                    actions_taken=actions,
                    error=f"{type(exc).__name__}: {exc}",
                    checked_at=now_str,
                )
            except BaseException as exc:
                # 用户点了终止（keys.StopRequested，故意不继承 Exception）：闸门只在还没过账时抛 → Back 退出、不发布
                if type(exc).__name__ != "StopRequested" or self._post_clicked:
                    raise
                self.log(f"[终止] {expected.voucher_no} 已在键鼠动作前停下，没有发布，Back 退出")
                try:
                    self._close_without_save(form)
                except Exception:
                    pass
                return ReleaseResult(
                    voucher_no=expected.voucher_no,
                    invoice_no=expected.invoice_no,
                    pdf_path=expected.pdf_path,
                    overall_status="失败",
                    actions_taken=actions,
                    released=False,
                    error="用户已终止任务（未发布）",
                    checked_at=now_str,
                )

    def _ensure_purchase_details_tab(self, form) -> None:
        """确保表单停在第一页 Purchase Details；切不过去就报错，绝不在错误页面读字段。"""
        erp = self._erp
        active_fn = getattr(erp, "_other_details_active", None)
        if not callable(active_fn):
            return
        for attempt in range(4):
            if not active_fn(form):
                return
            self.log(f"[读取] 表单停在 Other Details 页签，点回第一页 Purchase Details（第 {attempt + 1} 次）")
            erp.activate(form, maximize=True)
            time.sleep(0.4)
            erp.click(PURCHASE_DETAILS_TAB[0], PURCHASE_DETAILS_TAB[1], 1.8)
            time.sleep(1.5)
        if active_fn(form):
            raise RuntimeError("切回第一页 Purchase Details 失败，停止核对（不在错误页面读字段）")

    def _read_erp_snapshot(self, form, expected: InvoiceExpected) -> ErpSnapshot:
        """只读采集发布前所需的 9 项字段。"""
        erp = self._erp
        snap = ErpSnapshot()

        self.log(f"[读取] 正在读取 {expected.voucher_no} 第一页 Purchase Details（4 项）...")
        # 2026-11-30 08:31 实测：ERP 会记住上一张票停留的页签，新表单直接打开在 Other Details，
        # 第一页坐标读到的是 Due Date（23-Nov）→ 误判 11 月票熔断。读第一页前确认不在 Other Details。
        self._ensure_purchase_details_tab(form)
        snap.voucher_no = str(erp.read_voucher_no(form) or expected.voucher_no).strip()
        snap.invoice_no = str(erp.read_near(form, 120, 165) or "").strip()
        snap.voucher_date = str(erp.read_near(form, 400, 114) or "").strip()
        snap.invoice_date = str(erp.read_near(form, 400, 165) or "").strip()
        snap.supply_date = str(erp.read_near(form, 400, 275) or "").strip()

        self.pause_check()
        self.log(f"[读取] 切换到第二页 Other Details（4 项）...")
        if hasattr(erp, "select_form_tab"):
            # erp_entry.select_form_tab 只认 "other details"；传 "other" 会直接返回 False 不切页（2026-11-29 实测）
            if not erp.select_form_tab(form, "other details"):
                raise RuntimeError("切换到 Other Details 页签失败，停止核对（不在错误页面读字段）")
            time.sleep(0.6)
        # 切页后控件内容可能还没加载出来（2026-11-29 实测 019177 四项全读成空）：全空就等 2 秒重读，最多 3 次
        for attempt in range(3):
            snap.effective_date = str(erp.read_near(form, 120, 114) or "").strip()
            snap.due_date = str(erp.read_near(form, 400, 114) or "").strip()
            snap.purchase_account = str(erp.read_near(form, 850, 114) or "").strip()
            snap.cost_center = str(erp.read_near(form, 850, 170) or "").strip()
            if any((snap.effective_date, snap.due_date, snap.purchase_account, snap.cost_center)):
                break
            self.log(f"[读取] Other Details 4 项全为空，等 2 秒重读（第 {attempt + 1}/3 次）")
            time.sleep(2.0)

        self.pause_check()
        self.log(f"[读取] 打开 Document Viewer 核对 PDF 附件发票号...")
        snap.attachment_present, snap.attachment_invoice_no = self._read_attachment_invoice_no(
            form, expected_invoice_no=expected.invoice_no
        )

        return snap

    def _open_attachments_menu(self, form) -> None:
        """点底栏 Attach，等下拉菜单真的弹出，再点菜单第一项 Attachments。

        2026-11-29 实测：ERP 忙时下拉菜单延迟弹出，原来立刻盲点 (1100,890) 落空，查看器打不开被误判无附件。
        菜单实测 (998,870)-(1236,969)：第一项 Attachments，第二项 Attach Multiple Files（不能点）。
        """
        erp = self._erp
        # 2026-12-02 实测慢网络：8s×2 次都没等到菜单（020064），放宽到 15s×3 次
        menu = None
        for attempt in range(3):
            erp.click(1163, 986, wait=0.3)
            menu = _wait_context_menu(erp, seconds=15.0, width_range=(150, 320), height_range=(60, 160))
            if menu is not None:
                break
            self.log(f"[读取] 点 Attach 后 15s 未见下拉菜单（第 {attempt + 1}/3 次），按 Esc 后再点")
            keys_mod = getattr(erp, "keys", None)
            if keys_mod is not None:
                keys_mod.tap("esc", 0.5)
        if menu is None:
            self.log("[读取] Attach 下拉菜单仍未出现，不盲点菜单项")
            return
        ml, mt, _mr, _mb = menu
        self.log(f"[读取] Attach 菜单在 ({ml},{mt})，点第一项 Attachments ({ml + 100}, {mt + 22})")
        erp.click(ml + 100, mt + 22, wait=1.8)

    def _read_attachment_invoice_no(self, form, expected_invoice_no: str = "") -> tuple[bool, str]:
        """点击底部 Attach → Attachments 打开 Document Viewer 核对 PDF 附件发票号。"""
        erp = self._erp
        try:
            erp.activate(form, maximize=True)
            time.sleep(0.5)
            _dismiss_file_picker_dialog(erp, self.log)

            self._open_attachments_menu(form)

            viewer = None
            # 慢网下 Document Viewer 要十几秒到几十秒才出来（2026-11-29 实测 018938 超过 12s，被误判无附件）；
            # 真无附件会弹选文件框，下面会立刻识别，不会白等
            deadline = time.time() + 60.0
            reclick_at = time.time() + 30.0  # 照 QuickDice-AI-inspect：查看器迟迟不出来就重点一次 Attach → Attachments
            reclicked = False
            next_popup_check = time.time() + 3.0
            while time.time() < deadline:
                # 异常框会挡住查看器（2026-11-29 实测 019544/019547 因此被误判无附件）：每 3s 清一次弹窗，弹过就放弃本单重开
                if time.time() >= next_popup_check:
                    next_popup_check = time.time() + 3.0
                    dismiss_erp_popups(erp, self.log)
                    if getattr(erp, "FORM_RELOAD", False):
                        raise _FormBroken("等附件查看器时弹出未经处理的异常框")
                if not reclicked and time.time() >= reclick_at:
                    reclicked = True
                    self.log("[读取] 30s 未见 Document Viewer，重点一次 Attach → Attachments")
                    erp.activate(form, maximize=True)
                    self._open_attachments_menu(form)
                if _dismiss_file_picker_dialog(erp, self.log):
                    time.sleep(0.6)
                    close_document_viewer(erp, None, self.log)
                    return False, ""
                viewer = erp.find("Document Viewer")
                if viewer is not None:
                    break
                time.sleep(0.5)

            if viewer is None:
                _dismiss_file_picker_dialog(erp, self.log)
                dismiss_erp_popups(erp, self.log)
                close_document_viewer(erp, None, self.log)  # 姗姗来迟的查看器关掉，免得残留挡住后面的 Back
                if getattr(erp, "FORM_RELOAD", False):
                    raise _FormBroken("等附件查看器时弹出未经处理的异常框")
                # 既没弹选文件框、也没出查看器：说不清是没附件还是表单坏了。第一次按加载失败重开，第二次才判定
                if self._attempt < self._max_attempts:
                    raise _FormBroken("60s 未出现附件查看器、也未弹选文件框（疑似表单加载异常）")
                self.log("[读取] 重开后仍未出现 Document Viewer、也未弹选文件框，判为附件查看器未打开")
                self._attach_note = "附件查看器未打开（未弹选文件框，重开后仍如此，请人工查看附件）"
                return False, ""

            erp.activate(viewer, maximize=True)
            if _dismiss_file_picker_dialog(erp, self.log):
                close_document_viewer(erp, viewer, self.log)
                return False, ""

            time.sleep(6.0)
            if _dismiss_file_picker_dialog(erp, self.log):
                close_document_viewer(erp, viewer, self.log)
                return False, ""

            # 截图前必须确认查看器真在前台：被表单挡住时截到的是表单，会把有附件误判成无附件
            import win32gui

            for _ in range(3):
                if win32gui.GetForegroundWindow() == viewer.handle:
                    break
                erp.activate(viewer, maximize=True)
                time.sleep(1.0)
            if win32gui.GetForegroundWindow() != viewer.handle:
                close_document_viewer(erp, viewer, self.log)
                raise _FormBroken("Document Viewer 切不到前台，无法截图核对附件")

            from PIL import ImageGrab

            r = viewer.rectangle()
            bbox = (r.left, r.top, r.right, r.bottom)
            cx = (r.left + r.right) // 2
            cy = r.top + int((r.bottom - r.top) * 0.5)

            def _norm_inv(s: str) -> str:
                return re.sub(r"[^A-Z0-9]", "", (s or "").upper())

            def _preview_sig() -> bytes:
                im = ImageGrab.grab(
                    bbox=(r.left + 40, r.top + 80, max(r.left + 100, r.right - 40), max(r.top + 140, r.bottom - 90))
                )
                return im.convert("L").resize((48, 48)).tobytes()

            def _scroll_viewer_down() -> None:
                user32 = ctypes.windll.user32
                user32.SetCursorPos(int(cx), int(cy))
                time.sleep(0.08)
                for _ in range(6):
                    user32.mouse_event(0x0800, 0, 0, -120, 0)
                    time.sleep(0.06)
                time.sleep(0.35)

            ime_before: dict[int, tuple[int, int, int, int]] = {}

            def _zoom_out_viewer(notches: int = 3) -> None:
                """Ctrl + 鼠标滚轮向下缩小附件（用户 2026-12-02 指出：有的附件上传后是放大的，发票号在视野外）。"""
                nonlocal ime_before
                ime_before = _visible_ime_windows()
                user32 = ctypes.windll.user32
                erp.click(cx, cy, wait=0.25)  # 先让查看器拿到焦点
                user32.SetCursorPos(int(cx), int(cy))
                user32.keybd_event(0x11, 0, 0, 0)  # Ctrl 按下
                time.sleep(0.08)
                try:
                    for _ in range(notches):
                        user32.mouse_event(0x0800, 0, 0, -120, 0)
                        time.sleep(0.15)
                finally:
                    user32.keybd_event(0x11, 0, 2, 0)  # Ctrl 抬起（无论如何都要松开）
                time.sleep(0.8)
                _close_ime_popup(ime_before, self.log)

            def _pagedown_viewer() -> None:
                user32 = ctypes.windll.user32
                user32.keybd_event(0x22, 0, 0, 0)
                user32.keybd_event(0x22, 0, 2, 0)
                time.sleep(0.5)

            exp_norm = _norm_inv(expected_invoice_no)
            best_has_pdf = False
            best_inv_no = ""
            prev_sig: bytes | None = None
            max_scrolls = 5

            for step in range(max_scrolls + 1):
                if step > 0:
                    if step == 1:
                        erp.click(cx, cy, wait=0.25)
                    _scroll_viewer_down()
                    cur_sig = _preview_sig()
                    if prev_sig is not None and cur_sig == prev_sig:
                        _pagedown_viewer()
                        cur_sig = _preview_sig()
                        if cur_sig == prev_sig:
                            self.log(f"[读取] Document Viewer 已滚动到 PDF 底部（第 {step} 屏无变化）")
                            break
                    prev_sig = cur_sig
                    time.sleep(0.4)
                else:
                    prev_sig = _preview_sig()

                try:
                    shot_dir = self.cfg.resolved_output_dir() / "screens"
                    shot_dir.mkdir(parents=True, exist_ok=True)
                    ImageGrab.grab(bbox=bbox).save(shot_dir / "viewer-last.png")
                except Exception:
                    pass

                has_pdf, inv_no, is_inv_page = read_attachment_page_from_screen(bbox, self.bridge)
                inv_no = self._drop_vat_like(inv_no, expected_invoice_no)
                if has_pdf:
                    best_has_pdf = True
                if inv_no and (is_inv_page or not best_inv_no):
                    best_inv_no = inv_no

                self.log(
                    f"[读取] Document Viewer 第 {step} 屏：has_pdf={has_pdf} | 发票页={is_inv_page} | 附件发票号={inv_no or '空'}"
                )

                if not has_pdf:
                    break
                if inv_no and exp_norm and _norm_inv(inv_no) == exp_norm:
                    break
                if is_inv_page and inv_no and not exp_norm:
                    break

                if step == 0:
                    # 第一屏没对上：附件可能是放大显示的，先 Ctrl+滚轮缩小看整页再读一次，再照常往下滚
                    _zoom_out_viewer()
                    has_pdf2, inv_no2, is_inv_page2 = read_attachment_page_from_screen(bbox, self.bridge)
                    inv_no2 = self._drop_vat_like(inv_no2, expected_invoice_no)
                    if has_pdf2:
                        best_has_pdf = True
                    if inv_no2 and (is_inv_page2 or not best_inv_no):
                        best_inv_no = inv_no2
                    self.log(
                        f"[读取] Document Viewer 缩小后：has_pdf={has_pdf2} | 发票页={is_inv_page2} | 附件发票号={inv_no2 or '空'}"
                    )
                    if inv_no2 and exp_norm and _norm_inv(inv_no2) == exp_norm:
                        break
                    if is_inv_page2 and inv_no2 and not exp_norm:
                        break
                    prev_sig = _preview_sig()

            _close_ime_popup(ime_before, self.log)  # 关查看器前再查一次输入法工具栏，免得挡住按钮造成误点
            close_document_viewer(erp, viewer, self.log)
            return best_has_pdf, best_inv_no
        except _FormBroken:
            raise
        except Exception as exc:
            _dismiss_file_picker_dialog(erp, self.log)
            self.log(f"[警告] 检查 PDF 附件异常：{exc}")
            return False, ""

    def _trigger_post(self, form) -> None:
        """触发 Post to Ledgers：用快捷键 Alt+L。

        2026-11-29 实测：鼠标点按钮（y=1008、y=994 都试过）连续两张 30s 无反应，补发 Alt+L 后才弹确认框。
        """
        erp = self._erp
        erp.activate(form, maximize=True)
        time.sleep(0.4)
        _last_gate(erp)            # 过账前最后一次看终止（2026-12-06）：点了终止就在这里停，绝不发 Alt+L
        self._post_clicked = True  # 从这里起出错不能再走 Back；输入闸门也不再打断（过账不可撤回）
        self.log("[发布] 发送快捷键 Alt+L 触发 Post to Ledgers")
        self._send_post_hotkey()

    def _click_post_to_ledgers_button(self, form) -> None:
        """兜底：按窗口矩形比例点击底栏 Post to Ledgers 按钮中心（UIA 实测按钮 x 955~1113，y 969~1019）。

        不再遍历 form.descendants() 找按钮：底栏按钮不是 win32 子窗口，永远找不到，白白耗时十几秒。
        """
        erp = self._erp
        erp.activate(form, maximize=True)
        time.sleep(0.4)
        _last_gate(erp)            # 过账前最后一次看终止
        self._post_clicked = True
        r = form.rectangle()
        px = int(r.left + (r.right - r.left) * POST_TO_LEDGERS_X_RATIO)
        py = int(r.bottom - POST_BUTTON_Y_OFFSET)
        self.log(f"[发布] 点击底栏 Post to Ledgers ({px}, {py})")
        erp.click(px, py, wait=1.5)

    def _post_to_ledgers(self, form, voucher_no: str, timeout_seconds: float = 300.0) -> tuple[bool, list[str], str]:
        """触发 Post to Ledgers，依次处理 3 个确认/成功弹窗，并校验底栏按钮已变灰。

        慢网实测：Alt+L 后第一个弹窗约 4~42s 才出，「Posted Successfully」又晚十几秒，原 90s 上限会把成功发布误判成发布异常。
        """
        erp = self._erp
        actions: list[str] = []

        self._trigger_post(form)
        actions.append("Alt+L 触发 Post to Ledgers")

        posted_seen = False
        alt_l_retried = False
        dialog_seen = False  # 只要出现过任一发布弹窗，就绝不再补触发，防止重复发布
        start_ts = time.time()
        deadline = start_ts + timeout_seconds

        while time.time() < deadline:
            handled_any = False
            for w in (erp.windows() if hasattr(erp, "windows") else []):
                try:
                    if not w.is_visible():
                        continue
                    cls = w.class_name()
                    title = (w.window_text() or "").strip()
                    if cls != "#32770" and "confirm" not in title.lower() and "verified" not in title.lower() and "approval" not in title.lower() and "posted" not in title.lower():
                        continue
                    # 跳过文件选择框和主表单
                    if "vat purchase" in title.lower() or "document viewer" in title.lower():
                        continue

                    body_parts: list[str] = []
                    buttons: list[tuple[str, int, object]] = []
                    for c in w.descendants():
                        try:
                            c_cls = c.class_name()
                            c_txt = (c.window_text() or "").strip()
                            c_id = c.control_id() if hasattr(c, "control_id") else -1
                            if c_cls == "Button" or "button" in c_cls.lower():
                                buttons.append((c_txt, c_id, c))
                            elif c_txt:
                                body_parts.append(c_txt)
                        except Exception:
                            continue

                    body = " ".join(body_parts)
                    kind = classify_post_dialog(title, body)
                    if kind == "confirm_close_app":
                        # 绝不点 Close，只点 Cancel
                        self._click_dialog_button(w, buttons, prefer_ids=(2,), prefer_texts=("cancel", "取消", "否"))
                        self.log("[安全拦截] 遇到 Close the application? 弹窗，已点 Cancel")
                        handled_any = True
                        continue

                    if kind == "verify_and_approve":
                        self._click_dialog_button(w, buttons, prefer_ids=(6,), prefer_texts=("是", "yes"))
                        self.log(f"[发布] 弹窗「{title}」已点击 是(Y)/Yes")
                        actions.append("确认 Voucher is not Verified (是)")
                        handled_any = True
                        time.sleep(1.0)
                        continue

                    if kind == "approval_success":
                        self._click_dialog_button(w, buttons, prefer_ids=(1, 2), prefer_texts=("确定", "ok"))
                        self.log(f"[发布] 弹窗「{title}」已点击 确定/OK")
                        actions.append("确认 Approval Successful")
                        handled_any = True
                        time.sleep(1.0)
                        continue

                    if kind in ("posted_success", "posted_already"):
                        self._click_dialog_button(w, buttons, prefer_ids=(1, 2), prefer_texts=("确定", "ok"))
                        self.log(f"[发布] 弹窗「{title}」已点击 确定/OK")
                        actions.append("确认 Purchase Bill Posted Successfully" if kind == "posted_success"
                                       else "ERP 提示本票已过账（Posted Already），以底栏变灰为准")
                        posted_seen = True
                        handled_any = True
                        time.sleep(1.5)
                        continue

                    if kind == "ignorable":
                        self._click_dialog_button(w, buttons, prefer_ids=(1, 2), prefer_texts=("确定", "ok"))
                        self.log(f"[发布] 弹窗「{title}」（{body[:60]}）与发布无关，已点确定，继续等待发布弹窗")
                        actions.append(f"忽略提示：{body[:60]}")
                        time.sleep(1.0)
                        continue

                    if kind == "error":
                        self._click_dialog_button(w, buttons, prefer_ids=(1, 2), prefer_texts=("确定", "ok"))
                        err_msg = f"ERP 发布弹窗报错：{title} - {body[:160]}"
                        self.log(f"[发布失败] {err_msg}")
                        actions.append(err_msg)
                        return False, actions, err_msg
                except Exception:
                    continue

            # 如果已经点掉 Purchase Bill Posted Successfully，检查底栏是否变灰
            if posted_seen:
                greyed, note = is_form_already_released(form)
                if greyed:
                    actions.append(f"校验通过：{note}")
                    return True, actions, ""
                # 再等一小会刷新 UI 后复查一次
                time.sleep(1.5)
                greyed2, note2 = is_form_already_released(form)
                if greyed2:
                    actions.append(f"校验通过：{note2}")
                else:
                    actions.append("已收到 Purchase Bill Posted Successfully 弹窗")
                return True, actions, ""

            if handled_any:
                dialog_seen = True

            # Alt+L 后 POST_DIALOG_GRACE_SECONDS 内没有任何弹窗、底栏也没变灰 → 兜底点一次按钮中心（只补一次）。
            # 出现过任一发布弹窗就绝不补触发，防止重复发布。
            if not dialog_seen and not alt_l_retried and (time.time() - start_ts) >= POST_DIALOG_GRACE_SECONDS:
                greyed_now, note_now = is_form_already_released(form)
                if greyed_now:
                    actions.append(f"底栏已变灰({note_now})")
                    return True, actions, ""
                alt_l_retried = True
                try:
                    self.log(f"[发布] Alt+L 后 {POST_DIALOG_GRACE_SECONDS:.0f}s 未见确认弹窗，兜底点击 Post to Ledgers 按钮")
                    self._click_post_to_ledgers_button(form)
                    actions.append("兜底点击 Post to Ledgers 按钮")
                except Exception as exc:
                    # 已经触发过发布：这里出错不能抛出去走 Back（Back 清弹窗会顺手点「是」）
                    self.log(f"[发布] 兜底点击失败（{exc}），继续等待弹窗")

            time.sleep(0.5)

        # 超时前最后再查一次底栏是否已变灰
        greyed_end, note_end = is_form_already_released(form)
        if greyed_end:
            actions.append(f"底栏已变灰({note_end})")
            return True, actions, ""
        return False, actions, f"点击 Post to Ledgers 后等待发布确认超时（{timeout_seconds:.0f}s）"

    def _click_dialog_button(
        self,
        dialog_win,
        buttons: list[tuple[str, int, object]],
        prefer_ids: tuple[int, ...],
        prefer_texts: tuple[str, ...],
    ) -> None:
        """按优先文本或控件 ID 点击弹窗按钮，兜底发送回车。

        2026-11-30 21:07 实测：本程序窗口盖在 ERP 弹窗上，click_input（真鼠标按坐标点）全点在本程序上，
        「Approval Successful」点了 300 秒没关掉。改为：先把弹窗切到前台，再给按钮发 BM_CLICK（不看遮挡），
        确认弹窗关了才算；没关再退回鼠标点击。
        """
        target = None
        for txt, _cid, btn in buttons:
            if any(p in txt.lower() for p in prefer_texts):
                target = btn
                break
        if target is None:
            for _txt, cid, btn in buttons:
                if cid in prefer_ids:
                    target = btn
                    break
        if target is not None:
            dlg_handle = getattr(dialog_win, "handle", None)
            btn_handle = getattr(target, "handle", None)
            if isinstance(btn_handle, int) and btn_handle:
                try:
                    if isinstance(dlg_handle, int) and dlg_handle:
                        try:
                            self._erp.activate(dialog_win)
                        except Exception:
                            pass
                    ctypes.windll.user32.PostMessageW(btn_handle, 0x00F5, 0, 0)  # BM_CLICK
                    for _ in range(10):
                        time.sleep(0.2)
                        if isinstance(dlg_handle, int) and dlg_handle and not ctypes.windll.user32.IsWindow(dlg_handle):
                            return
                    if not (isinstance(dlg_handle, int) and dlg_handle):
                        return
                except Exception:
                    pass
            try:
                target.click_input()
                return
            except Exception:
                pass
        try:
            self._erp.activate(dialog_win)
        except Exception:
            pass
        keys_mod = getattr(self._erp, "keys", None)
        if keys_mod is not None and hasattr(keys_mod, "tap"):
            keys_mod.tap("enter", 0.3)

    def _drop_vat_like(self, inv_no: str, expected_invoice_no: str = "") -> str:
        """附件上读到的「发票号」若是沙特 VAT 税号（15 位、3 开头 3 结尾）就丢掉，按没读到处理。

        2026-12-02 实测：附件 Ctrl+滚轮缩小后整页可见，AI 把税号 377255381800003 当成发票号。
        期望发票号本身就是这串数字时不丢（极少见，避免误伤）。
        """
        digits = re.sub(r"\D", "", inv_no or "")
        if len(digits) == 15 and digits.startswith("3") and digits.endswith("3"):
            if re.sub(r"\D", "", expected_invoice_no or "") != digits:
                self.log(f"[读取] 附件读到的 {inv_no} 像 VAT 税号，不当发票号")
                return ""
        return inv_no

    def _close_form_by_x(self, form) -> None:
        """发布成功后，直接点击 VAT Purchase Edit Form 右上角 X 关闭发票页（绝不碰 ERP 主窗口）。"""
        erp = self._erp
        try:
            # ERP 忙时 pywinauto 的 window_text 会超时返回空，导致误走 Back（2026-11-29 实测每张多花 40s）；
            # 先用 win32 直接读标题
            title = ""
            try:
                import win32gui

                title = _safe_text(form.handle) or ""
            except Exception:
                pass
            title = (title or form.window_text() or "").lower()
            if "vat purchase edit form" not in title:
                self._close_without_save(form)
                return
            erp.activate(form, maximize=True)
            time.sleep(0.3)
            r = form.rectangle()
            x_btn_x = int(r.right - 22)
            x_btn_y = int(r.top + 16)
            self.log(f"[关闭] 点击发票页右上角 X ({x_btn_x}, {x_btn_y})")
            erp.click(x_btn_x, x_btn_y, wait=1.5)

            # 等待表单消失（最多 12s），若仍存在则兜底用 Back
            deadline = time.time() + 12.0
            while time.time() < deadline:
                dismiss_erp_popups(erp, self.log)
                if erp.find("VAT Purchase Edit Form") is None:
                    return
                time.sleep(0.8)
            self.log("[关闭] 点击 X 后表单未消失，兜底调用 Back 关闭")
            self._close_without_save(form)
        except Exception as exc:
            self.log(f"[关闭] 点击右上角 X 异常({exc})，兜底调用 Back")
            self._close_without_save(form)

    def _close_without_save(self, form) -> None:
        """不保存退出：点 Back 放弃。绝不用 close_form（WM_CLOSE 会被 ERP 当成保存）。"""
        fn = getattr(self._erp, "discard_form", None)
        ok = False
        if callable(fn):
            try:
                ok = bool(fn(form))
            except Exception as exc:
                self.log(f"[放弃本单] Back 放弃异常：{exc}")
        if not ok:
            self.log("[警告] Back 放弃本单失败，表单可能还开着，请人工检查（未用 WM_CLOSE 硬关）")


_IME_PROCESSES = {
    "ctfmon.exe", "textinputhost.exe", "chsime.exe", "chtime.exe", "imebroker.exe",
    "sogouimebroker.exe", "sgtool.exe", "qqpinyin.exe", "baiduime.exe", "baidupinyin.exe",
}
_IME_CLASS_MARKS = ("ime", "msctf", "sopy", "sogou", "qqpinyin", "baidupinyin", "candidate")


def _visible_ime_windows() -> dict[int, tuple[int, int, int, int]]:
    """当前可见的输入法窗口（工具栏 / 候选框）句柄 → 窗口矩形。按进程名或窗口类名识别，认不出就当不是。

    记矩形是因为系统常驻一个 TextInputHost 窗口，工具栏可能就画在它里面（句柄不变、位置大小变）。
    """
    found: dict[int, tuple[int, int, int, int]] = {}
    try:
        import psutil
        import win32gui
        import win32process

        # 用虚拟屏幕尺寸，和 GetWindowRect 同一 DPI 口径
        screen_area = max(1, ctypes.windll.user32.GetSystemMetrics(0) * ctypes.windll.user32.GetSystemMetrics(1))

        def _visit(h, _acc):
            if not win32gui.IsWindowVisible(h):
                return
            cls = (win32gui.GetClassName(h) or "").lower()
            name = ""
            try:
                name = psutil.Process(win32process.GetWindowThreadProcessId(h)[1]).name().lower()
            except Exception:
                pass
            if name in _IME_PROCESSES or any(m in cls for m in _IME_CLASS_MARKS):
                rect = tuple(win32gui.GetWindowRect(h))
                w, hgt = rect[2] - rect[0], rect[3] - rect[1]
                # 系统常驻的「Windows 输入体验」(TextInputHost CoreWindow) 是全屏透明窗口，不是工具栏；
                # 2026-12-02 实测它的尺寸会因 DPI 感知不同读成 1536×864 或 1920×1080，被误判成「弹出」。
                # 真工具栏/候选框只是一小条：超过半屏的一律不算。
                if w > 0 and hgt > 0 and w * hgt < screen_area * 0.5:
                    found[h] = rect

        win32gui.EnumWindows(_visit, None)
    except Exception:
        pass
    return found


def _close_ime_popup(before: dict[int, tuple[int, int, int, int]], log_fn) -> None:
    """Ctrl 缩放后若新冒出输入法工具栏，单按一次 Ctrl 关掉（用户 2026-12-02 要求）。

    要灵活：不是所有电脑按 Ctrl 都会弹输入法工具栏，没新冒出来就什么都不按，免得把输入法来回切换。
    「新冒出」= 新句柄，或原有输入法窗口的位置/大小变了。
    """
    now = _visible_ime_windows()
    new = {h for h, r in now.items() if before.get(h) != r}
    if not new:
        return
    user32 = ctypes.windll.user32
    user32.keybd_event(0x11, 0, 0, 0)
    time.sleep(0.05)
    user32.keybd_event(0x11, 0, 2, 0)
    time.sleep(0.6)
    after = _visible_ime_windows()
    left = {h for h in new if h in after and after[h] == now[h]}
    log_fn(f"[读取] Ctrl 缩放后弹出输入法窗口 {len(new)} 个，已再按一次 Ctrl" + ("，仍未消失" if left else "，已关闭"))


class _FormBroken(RuntimeError):
    """表单弹过「未经处理的异常」框：本票加载失败，内容无效，需放弃重开。"""


class _NoopCtx:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

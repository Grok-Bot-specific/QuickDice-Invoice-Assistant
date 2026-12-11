"""ERP 寻票与打开模块（VAT Purchase Register → Search → PurchaseVoucherNo → 右键 Edit Invoice）。

严格遵守用户规定与操作技巧：
1. 开工前先确保后台 Radmin LAN 在线。
2. 可选收起右上角 Minimize the Ribbon (Ctrl+F1) 让表单区更大；可拖拽 PurchaseVoucherNo 列宽防止凭证号被遮挡。
3. 在 VAT Purchase Register 底部只允许点击「Search」按钮，绝不点击其他底部按钮；绝不碰日期筛选框。
4. 在 PurchaseVoucherNo 搜索框输入凭证号（PUR-...）定位（也支持滚轮滚动查找）。
5. 定位到对应条目后，鼠标移到该行 → **右键** → 点击右键菜单第一项 **Edit Invoice** 进入 VAT Purchase Edit Form
   （绝不误点下面的 Cancel VAT Purchase）。
6. 如列表为空白，走 network_guard（查网 → 查 Radmin LAN → Show Records 最多重试 15 次）。
"""
from __future__ import annotations

import ctypes
from dataclasses import dataclass
import time
from typing import Callable

from .network_guard import (
    ai_patrol_recover_register,
    close_lingering_erp_modals,
    discard_edit_form,
    dismiss_erp_popups,
    find_show_records_pos,
    recover_blank_register,
)

# 1920x1080 DPI 125% 实测坐标（支持顶栏 Ribbon 展开与收起自动适配）
REGISTER_COORDS = {
    "minimize_ribbon_btn": (1902, 163),   # 右上角 Minimize the Ribbon (Ctrl+F1)
    "voucher_col_divider": (145, 468),    # PurchaseVoucherNo 列右侧分隔线（可右拖拉宽）
    "voucher_col_drag_to": (235, 468),    # 拉宽后位置，使 PUR-2026-xxxxxx 完整显示
    "search_btn": (335, 965),             # 底部「Search」按钮中心（唯一允许点的底部按钮，不随 Ribbon 移动）
    "voucher_filter_cell": (96, 522),     # 兜底默认坐标（实际由 _find_filter_row_y 动态定位）
    "first_result_row": (500, 576),       # 兜底默认坐标（实际由 filter_y + 54 动态定位）
    "edit_invoice_offset": (100, 22),     # 右键菜单第一项「Edit Invoice」文字中心相对右键点的偏移
}


def _find_filter_row_y() -> int | None:
    """动态查找 PurchaseVoucherNo 列下绿色 ab 筛选图标的中心 y（兼容 Ribbon 展开/收起，严格避开顶部绿色磁贴）。"""
    try:
        from PIL import ImageGrab

        # 绿色 ab 筛选图标一定位于 Show Records 按钮下方 100~220px 处，绝不会落到顶部绿色磁贴里
        _sx, show_y = find_show_records_pos()
        y_min = max(340, show_y + 100)
        y_max = min(600, y_min + 180)
        img = ImageGrab.grab(bbox=(15, y_min, 120, y_max)).convert("RGB")
        px = img.load()
        ys: list[int] = []
        for y in range(0, img.height, 2):
            for x in range(0, img.width, 2):
                r, g, b = px[x, y]
                if g >= 110 and (g - r) >= 30 and (g - b) >= 25:
                    ys.append(y_min + y)
        if len(ys) >= 8:
            ys.sort()
            return ys[len(ys) // 2]
        return None
    except Exception:
        return None


def _filter_row_is_open() -> bool:
    """检测 PurchaseVoucherNo 列下的筛选栏是否已展开（查找绿色 ab 筛选图标像素）。"""
    return _find_filter_row_y() is not None

MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_WHEEL = 0x0800


def _right_click(x: int, y: int, wait: float = 0.6) -> None:
    user32 = ctypes.windll.user32
    user32.SetCursorPos(int(x), int(y))
    time.sleep(0.1)
    user32.mouse_event(MOUSEEVENTF_RIGHTDOWN, 0, 0, 0, 0)
    time.sleep(0.05)
    user32.mouse_event(MOUSEEVENTF_RIGHTUP, 0, 0, 0, 0)
    time.sleep(wait)


def _drag_left(x1: int, y1: int, x2: int, y2: int, steps: int = 8) -> None:
    user32 = ctypes.windll.user32
    user32.SetCursorPos(int(x1), int(y1))
    time.sleep(0.15)
    user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    for i in range(1, steps + 1):
        nx = int(x1 + (x2 - x1) * i / steps)
        ny = int(y1 + (y2 - y1) * i / steps)
        user32.SetCursorPos(nx, ny)
        time.sleep(0.03)
    user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
    time.sleep(0.25)


def _scroll_at(x: int, y: int, notches: int = -3) -> None:
    """在表单区滚轮滚动（notches < 0 向下滚，> 0 向上滚）。"""
    user32 = ctypes.windll.user32
    user32.SetCursorPos(int(x), int(y))
    time.sleep(0.08)
    user32.mouse_event(MOUSEEVENTF_WHEEL, 0, 0, int(notches * 120), 0)
    time.sleep(0.25)


@dataclass(frozen=True)
class LocateResult:
    ok: bool
    voucher_no: str
    form_window: object | None = None
    message: str = ""


class ErpVoucherLocator:
    """在 VAT Purchase Register 通过 Search + PurchaseVoucherNo → 右键 Edit Invoice 打开指定凭证。"""

    def __init__(
        self,
        erp_entry_mod,
        max_refresh_retries: int = 15,
        log_fn: Callable[[str], None] | None = None,
        bridge=None,
        output_dir=None,
        erp_user_id: str = "",
        erp_password: str = "",
    ):
        self.erp = erp_entry_mod
        self.max_refresh_retries = max_refresh_retries
        self.log = log_fn or (lambda msg: None)
        self.bridge = bridge
        self.output_dir = output_dir
        self.erp_user_id = (erp_user_id or "").strip()
        self.erp_password = erp_password or ""
        self._layout_prepared = False

    def _register_has_rows(self) -> bool:
        """像素检测 Register 表格数据区是否有行（自动兼容 Ribbon 展开与收起）。"""
        if self.erp is None:
            return False
        reg = self.erp.find("VAT Purchase Register")
        if reg is None:
            return False
        try:
            from PIL import ImageGrab

            fy = _find_filter_row_y()
            if fy is not None:
                y_start = fy + 38
            else:
                _sx, show_y = find_show_records_pos()
                y_start = show_y + 150
            y_end = min(840, y_start + 130)
            img = ImageGrab.grab(bbox=(40, y_start, 1200, y_end)).convert("RGB")
            px = img.load()
            non_white = 0
            for y in range(0, img.height, 3):
                for x in range(0, img.width, 4):
                    r, g, b = px[x, y]
                    if r < 215 or g < 215 or b < 215:
                        non_white += 1
                        if non_white >= 50:
                            return True
            return False
        except Exception:
            return True

    def prepare_register_view(self, minimize_ribbon: bool = False, widen_voucher_col: bool = True) -> None:
        """可选优化视图：收起顶栏 Ribbon 增大表格区 + 拉宽 PurchaseVoucherNo 列防遮挡。"""
        if self._layout_prepared or self.erp is None:
            return
        if minimize_ribbon:
            mx, my = REGISTER_COORDS["minimize_ribbon_btn"]
            self.log(f"[视图优化] 点击右上角 Minimize the Ribbon ({mx}, {my})")
            self.erp.click(mx, my, wait=0.5)
        if widen_voucher_col:
            x1, y1 = REGISTER_COORDS["voucher_col_divider"]
            x2, y2 = REGISTER_COORDS["voucher_col_drag_to"]
            self.log(f"[视图优化] 拖拽拉宽 PurchaseVoucherNo 列 ({x1},{y1}) -> ({x2},{y2})")
            _drag_left(x1, y1, x2, y2)
        self._layout_prepared = True

    def scroll_grid(self, notches: int = -4) -> None:
        """在 Register 表格区滚轮滚动寻找凭证号。"""
        rx, ry = REGISTER_COORDS["first_result_row"]
        _scroll_at(rx, ry, notches=notches)

    def form_broken(self) -> bool:
        """本票表单是否弹过「未经处理的异常」框（加载失败、内容空白/无效）。"""
        return bool(getattr(self.erp, "FORM_RELOAD", False))

    def reset_form_broken(self) -> None:
        if self.erp is not None and hasattr(self.erp, "FORM_RELOAD"):
            self.erp.FORM_RELOAD = False

    # 2026-12-02 实测：慢网络下 020048 / 020059 / 020103 打开表单都超过 180s 被放弃（录票实测打开表单 10~41s，偶尔更久），放宽到 360s
    def open_voucher(self, voucher_no: str, wait_form_seconds: float = 360.0, max_reopen: int = 3) -> LocateResult:
        """打开凭证；若打开过程弹过「未经处理的异常」框（表单加载失败变空白），先 Back 放弃再重开（最多 max_reopen 次）。"""
        vno = (voucher_no or "").strip().upper()
        res = LocateResult(False, vno, None, "未打开")
        for attempt in range(1, max_reopen + 1):
            self.reset_form_broken()
            res = self._open_voucher_once(voucher_no, wait_form_seconds)
            if not res.ok or res.form_window is None:
                return res
            # 异常框常在表单出现后 1~2 秒才弹出，再清一轮弹窗后检查 FORM_RELOAD
            time.sleep(1.5)
            dismiss_erp_popups(self.erp, self.log)
            if not self.form_broken():
                return res
            self.log(
                f"[重开] {res.voucher_no} 打开时弹过「未经处理的异常」框（表单加载失败、内容无效），"
                f"先点 Back 放弃后重新打开（第 {attempt}/{max_reopen} 次）"
            )
            if not discard_edit_form(self.erp, res.form_window, self.log):
                self.reset_form_broken()
                return LocateResult(
                    False,
                    res.voucher_no,
                    None,
                    "表单加载失败（弹过异常框），且 Back 放弃未生效，已停止以防误判",
                )
            time.sleep(2.0)
            dismiss_erp_popups(self.erp, self.log)
            self.reset_form_broken()
        return LocateResult(
            False,
            res.voucher_no,
            None,
            f"连续 {max_reopen} 次打开都弹「未经处理的异常」框（表单加载失败），已放弃本票",
        )

    def _open_voucher_once(self, voucher_no: str, wait_form_seconds: float = 360.0) -> LocateResult:
        """按凭证号在 Register 页搜索定位，右键点 Edit Invoice 打开 VAT Purchase Edit Form。"""
        vno = (voucher_no or "").strip().upper()
        if not vno:
            return LocateResult(False, "", None, "缺少 ERP 凭证号（PUR-...），无法搜索定位")
        if self.erp is None:
            return LocateResult(False, vno, None, "未加载 ERP 自动化模块（请检查 QuickDice-AI-Project 路径）")

        dismiss_erp_popups(self.erp, self.log)
        self.reset_form_broken()
        close_lingering_erp_modals(self.erp, log_fn=self.log, close_edit_form=False)

        # 如果上一轮慢网络延迟弹出了旧的 Edit Form，先看是不是同一张票，不是就 Back 关掉清场
        existing_form = self.erp.find("VAT Purchase Edit Form")
        if existing_form is not None:
            cur_vno = str(self.erp.read_voucher_no(existing_form) or "").strip().upper()
            if cur_vno == vno:
                self.log(f"[寻票] 检测到 {vno} 的编辑表单已在屏幕打开，直接复用")
                self.erp.activate(existing_form, maximize=True)
                time.sleep(1.0)
                return LocateResult(True, vno, existing_form, f"复用已打开的凭证 {vno}")
            self.log(f"[清场] 发现残留表单 ({cur_vno or '未知'})，先点 Back 关闭")
            if not discard_edit_form(self.erp, existing_form, self.log):
                return LocateResult(
                    False, vno, None,
                    f"残留表单 ({cur_vno or '未知'}) 无法安全放弃（Back 未生效），为防误存已停止，请人工处理",
                )
            time.sleep(2.0)

        reg = self.erp.wait_for("VAT Purchase Register", seconds=20.0) if hasattr(self.erp, "wait_for") else self.erp.find("VAT Purchase Register")
        if reg is None and self.bridge is not None:
            self.log("[AI巡护] 未检测到 VAT Purchase Register 窗口，启动 AI 截屏巡护检查是否误切页签或掉线...")
            if ai_patrol_recover_register(
                self.erp,
                self.bridge,
                output_dir=self.output_dir,
                log_fn=self.log,
                max_rounds=5,
                erp_user_id=self.erp_user_id,
                erp_password=self.erp_password,
            ):
                reg = self.erp.wait_for("VAT Purchase Register", seconds=10.0) if hasattr(self.erp, "wait_for") else self.erp.find("VAT Purchase Register")
        if reg is None:
            return LocateResult(False, vno, None, "未找到 QuickDice 的 VAT Purchase Register 窗口（已等待 20s 并执行 AI 巡护），请先打开并停在该页面")

        # 2026-12-07 凌晨实测：断库后 ERP 弹「Close the application?」挡住主窗口，activate 直接抛错，
        # 连续 4 张一张没核。切不到前台就清一轮弹窗（含确认框只点 Cancel）再试，最多 3 次
        for attempt in range(1, 4):
            try:
                self.erp.activate(reg, maximize=True)
                break
            except RuntimeError as exc:
                if attempt == 3:
                    raise
                self.log(f"[寻票] 第 {attempt} 次切前台失败（{exc}），清弹窗后重试")
                dismiss_erp_popups(self.erp, self.log)
                time.sleep(3.0)
        time.sleep(0.5)

        if not self._register_has_rows():
            ok, msg = recover_blank_register(
                self.erp,
                self._register_has_rows,
                max_retries=self.max_refresh_retries,
                log_fn=self.log,
                bridge=self.bridge,
                output_dir=self.output_dir,
                erp_user_id=self.erp_user_id,
                erp_password=self.erp_password,
            )
            if not ok:
                return LocateResult(False, vno, None, msg)

        # 1. 确保搜索筛选栏已展开（已展开就不重复点，防止把 Search 开关点关掉）
        sx, sy = REGISTER_COORDS["search_btn"]
        if not _filter_row_is_open():
            for attempt in range(1, 3):
                self.log(f"[寻票] 第 {attempt} 次点击底部 Search 按钮 ({sx}, {sy}) 打开筛选栏")
                self.erp.click(sx, sy, wait=1.0)
                dismiss_erp_popups(self.erp, self.log)
                if _filter_row_is_open():
                    break
            if not _filter_row_is_open() and self.bridge is not None:
                self.log("[AI巡护介入] 连续点击 Search 无反馈，让 AI 截屏检查是否被弹窗或异常窗口遮挡...")
                ai_patrol_recover_register(
                    self.erp,
                    self.bridge,
                    output_dir=self.output_dir,
                    log_fn=self.log,
                    max_rounds=2,
                    erp_user_id=self.erp_user_id,
                    erp_password=self.erp_password,
                    force_visual_check=True,
                )
                if not _filter_row_is_open():
                    self.erp.click(sx, sy, wait=1.0)
                    dismiss_erp_popups(self.erp, self.log)
        else:
            self.log("[寻票] 检测到搜索筛选栏已展开，跳过点击 Search")

        if not _filter_row_is_open():
            return LocateResult(False, vno, None, "点击 Search 后仍未检测到绿色 ab 筛选栏，已停止（避免误操作列表）")

        # 2. 在 PurchaseVoucherNo 搜索栏输入凭证号并回车过滤（动态取绿色 ab 图标的 y，兼容 Ribbon 收起/展开）
        def _type_filter() -> int:
            dyn_fy = _find_filter_row_y()
            fx = REGISTER_COORDS["voucher_filter_cell"][0]
            fy = dyn_fy if dyn_fy is not None else REGISTER_COORDS["voucher_filter_cell"][1]
            self.log(f"[寻票] 在 PurchaseVoucherNo 搜索框 ({fx}, {fy}) 输入 {vno}")
            self.erp.click(fx, fy, wait=0.4)
            keys_mod = getattr(self.erp, "keys", None)
            paste_fn = getattr(self.erp, "paste", None)
            if keys_mod is not None and callable(paste_fn):
                keys_mod.chord("ctrl", "a")
                keys_mod.tap("back")
                paste_fn(vno)
                keys_mod.chord("ctrl", "v", pause=0.15)
                keys_mod.tap("enter")
            else:
                self.erp.set_field(reg, fx, fy, vno, "寻票搜索", enter=True, verify=False)
            time.sleep(2.5)
            dismiss_erp_popups(self.erp, self.log)
            return fy

        active_fy = _type_filter()

        # 若搜索后列表区仍全白（网络断开或 Error on Retrieving 导致空白），触发 Show Records 刷新恢复并重搜
        if not self._register_has_rows():
            self.log(f"[网络恢复] 搜索 {vno} 后列表为空白，启动网络检查与 Show Records 刷新恢复...")
            ok, msg = recover_blank_register(
                self.erp,
                self._register_has_rows,
                max_retries=self.max_refresh_retries,
                log_fn=self.log,
                bridge=self.bridge,
                output_dir=self.output_dir,
                erp_user_id=self.erp_user_id,
                erp_password=self.erp_password,
            )
            if not ok:
                return LocateResult(False, vno, None, msg)
            if not _filter_row_is_open():
                self.erp.click(sx, sy, wait=1.0)
                dismiss_erp_popups(self.erp, self.log)
            active_fy = _type_filter()
            if not self._register_has_rows():
                return LocateResult(False, vno, None, f"刷新恢复后仍未在当前日期范围找到凭证 {vno}（请检查 Register 日期区间）")

        keys_mod = getattr(self.erp, "keys", None)

        # 留一张搜索后的现场截图，便于坐标核查
        try:
            from pathlib import Path
            from PIL import ImageGrab
            shot_dir = Path(__file__).resolve().parents[2] / "output" / "screens"
            shot_dir.mkdir(parents=True, exist_ok=True)
            ImageGrab.grab().save(shot_dir / f"locate-{vno}.png")
        except Exception:
            pass

        # 3. 左键选中定位行 → 按 Esc 退出单元格文本编辑态 → 右键 → 立刻点击「Edit Invoice」（中间绝不截屏，防菜单关闭）
        self.reset_form_broken()
        rx = REGISTER_COORDS["first_result_row"][0]
        ry = active_fy + 54
        ox, oy = REGISTER_COORDS["edit_invoice_offset"]
        self.log(f"[寻票] 选中定位行 ({rx}, {ry}) → Esc 退编辑态 → 右键 → 立刻点击 Edit Invoice ({rx + ox}, {ry + oy})")
        self.erp.click(rx, ry, wait=0.35)
        if keys_mod is not None:
            keys_mod.tap("esc", 0.25)
        if keys_mod is not None and hasattr(keys_mod, "right_click"):
            keys_mod.right_click(rx, ry, 0.5)
            keys_mod.click(rx + ox, ry + oy, 1.0)
        else:
            _right_click(rx, ry, wait=0.5)
            self.erp.click(rx + ox, ry + oy, wait=1.0)

        # 4. 等待 VAT Purchase Edit Form 就绪
        deadline = time.time() + wait_form_seconds
        form = None
        while time.time() < deadline:
            dismiss_erp_popups(self.erp, self.log)
            form = self.erp.find("VAT Purchase Edit Form")
            if form is not None:
                break
            time.sleep(1.0)

        if form is None:
            return LocateResult(False, vno, None, f"右键 Edit Invoice 打开 {vno} 超时（{wait_form_seconds:.0f}s）")

        self.erp.activate(form, maximize=True)
        time.sleep(3.0)
        return LocateResult(True, vno, form, f"已通过 Edit Invoice 打开凭证 {vno}")

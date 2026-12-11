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
from .winutil import window_text as _safe_text

import ctypes
from dataclasses import dataclass
import time
from typing import Callable

from .network_guard import (
    ai_patrol_recover_register,
    close_lingering_erp_modals,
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


VOUCHER_COL_MIN_DIVIDER_X = 150  # 分隔线在此右边时 PUR-2026-xxxxxx 已完整显示（2026-11-29 实测默认在 x=159）


def _find_voucher_col_divider_x(y: int) -> int | None:
    """在表头行 y 处从左往右找 PurchaseVoucherNo 列右侧的蓝灰分隔线（实测颜色约 142,165,195）。

    原来写死 (145,468)，实测分隔线在 x=159：从 145 拖等于拖表头格本身，会把整列挪走。
    """
    try:
        from PIL import ImageGrab

        x_from, x_to = 100, 300
        img = ImageGrab.grab(bbox=(x_from, y - 1, x_to, y + 2)).convert("RGB")
        px = img.load()
        for x in range(img.width):
            r, g, b = px[x, 1]
            if r + g + b < 560 and (b - r) >= 35:
                return x_from + x
    except Exception:
        return None
    return None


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

def _wait_context_menu(
    erp_entry_mod,
    seconds: float = 8.0,
    width_range: tuple[int, int] = (250, 500),
    height_range: tuple[int, int] = (120, 300),
) -> tuple[int, int, int, int] | None:
    """等 Register 行的右键菜单弹出，返回菜单矩形。

    实测菜单是 ERP 进程里无标题的顶层窗口，约 379×201（4 项：Edit Invoice / Cancel VAT Purchase / Unlock / Clone），
    外面还套一层略大的阴影窗口；取尺寸落在菜单范围内、面积最小的那个。
    """
    try:
        import win32gui
        import win32process
    except Exception:
        return None
    pids_fn = getattr(erp_entry_mod, "erp_pids", None)
    deadline = time.time() + seconds
    while time.time() < deadline:
        pids = (pids_fn() if callable(pids_fn) else set()) or set()
        found: list[tuple[int, int, int, int]] = []

        def _cb(hwnd, _):
            try:
                if not win32gui.IsWindowVisible(hwnd) or (_safe_text(hwnd) or "").strip():
                    return True
                _tid, pid = win32process.GetWindowThreadProcessId(hwnd)
                if pids and pid not in pids:
                    return True
                l, t, r, b = win32gui.GetWindowRect(hwnd)
                if width_range[0] <= r - l <= width_range[1] and height_range[0] <= b - t <= height_range[1]:
                    found.append((l, t, r, b))
            except Exception:
                pass
            return True

        win32gui.EnumWindows(_cb, None)
        if found:
            return min(found, key=lambda x: (x[2] - x[0]) * (x[3] - x[1]))
        time.sleep(0.25)
    return None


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
            _x0, y1 = REGISTER_COORDS["voucher_col_divider"]
            x1 = _find_voucher_col_divider_x(y1)
            if x1 is None:
                self.log("[视图优化] 没找到 PurchaseVoucherNo 列分隔线，不拖拽（避免拖到表头格把列挪走）")
            elif x1 >= VOUCHER_COL_MIN_DIVIDER_X:
                self.log(f"[视图优化] PurchaseVoucherNo 列已够宽（分隔线 x={x1}），不用拉宽")
            else:
                x2 = REGISTER_COORDS["voucher_col_drag_to"][0]
                self.log(f"[视图优化] 拖拽拉宽 PurchaseVoucherNo 列 ({x1},{y1}) -> ({x2},{y1})")
                _drag_left(x1, y1, x2, y1)
        self._layout_prepared = True

    def scroll_grid(self, notches: int = -4) -> None:
        """在 Register 表格区滚轮滚动寻找凭证号。"""
        rx, ry = REGISTER_COORDS["first_result_row"]
        _scroll_at(rx, ry, notches=notches)

    def form_broken(self) -> bool:
        """本票表单是否弹过「未经处理的异常」框（erp_entry.dismiss_exception_dialogs 会把 FORM_RELOAD 置 True）。"""
        return bool(getattr(self.erp, "FORM_RELOAD", False))

    def reset_form_broken(self) -> None:
        if self.erp is not None and hasattr(self.erp, "FORM_RELOAD"):
            self.erp.FORM_RELOAD = False

    def discard_form(self, form) -> bool:
        """放弃本单（点 Back，不保存）。绝不用 WM_CLOSE：ERP 会把它当成保存（QuickDice-AI-Project 2026-11-19 实测）。"""
        fn = getattr(self.erp, "discard_form", None)
        if callable(fn):
            try:
                return bool(fn(form))
            except Exception as exc:
                self.log(f"[放弃本单] Back 放弃异常：{exc}")
                return False
        self.log("[放弃本单] erp_entry 没有 discard_form，不用 WM_CLOSE 硬关，留给人工处理")
        return False

    def open_voucher(self, voucher_no: str, wait_form_seconds: float = 300.0, max_reopen: int = 3) -> LocateResult:
        """打开凭证；表单弹过「未经处理的异常」框 = 本票加载失败，Back 放弃后重开（最多 max_reopen 次）。"""
        res = LocateResult(False, (voucher_no or "").strip().upper(), None, "未打开")
        for attempt in range(1, max_reopen + 1):
            res = self._open_voucher_once(voucher_no, wait_form_seconds)
            if not res.ok or res.form_window is None:
                return res
            # 异常框常在表单出现后几秒才弹（QuickDice-AI-Project 实测），再清一轮弹窗后判定
            time.sleep(1.5)
            dismiss_erp_popups(self.erp, self.log)
            if not self.form_broken():
                return res
            self.log(f"[重开] {res.voucher_no} 表单弹过未经处理的异常框（加载失败、内容无效），Back 放弃本单后重开（第 {attempt}/{max_reopen} 次）")
            if not self.discard_form(res.form_window):
                self.reset_form_broken()
                return LocateResult(False, res.voucher_no, None, "表单加载失败，且 Back 放弃不掉，停止（请人工关闭本票）")
            time.sleep(2.0)
            dismiss_erp_popups(self.erp, self.log)
            self.reset_form_broken()
        return LocateResult(False, res.voucher_no, None, f"连续 {max_reopen} 次打开都弹未经处理的异常框（表单加载失败），已放弃本票")

    def _open_voucher_once(self, voucher_no: str, wait_form_seconds: float = 300.0) -> LocateResult:
        """按凭证号在 Register 页搜索定位，右键点 Edit Invoice 打开 VAT Purchase Edit Form。"""
        vno = (voucher_no or "").strip().upper()
        if not vno:
            return LocateResult(False, "", None, "缺少 ERP 凭证号（PUR-...），无法搜索定位")
        if self.erp is None:
            return LocateResult(False, vno, None, "未加载 ERP 自动化模块（请检查 QuickDice-AI-Project 路径）")

        dismiss_erp_popups(self.erp, self.log)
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
            self.log(f"[清场] 发现残留表单 ({cur_vno or '未知'})，先点 Back 放弃（不用 WM_CLOSE，防止被当成保存）")
            if not self.discard_form(existing_form):
                return LocateResult(False, vno, None, "残留编辑表单用 Back 放弃不掉，停止（请人工关闭后再跑）")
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

        self.erp.activate(reg, maximize=True)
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
        rx = REGISTER_COORDS["first_result_row"][0]
        ry = active_fy + 54
        ox, oy = REGISTER_COORDS["edit_invoice_offset"]
        self.reset_form_broken()  # 只统计本次打开表单之后弹出的异常框
        self.log(f"[寻票] 选中定位行 ({rx}, {ry}) → Esc 退编辑态 → 右键 → 等菜单出现后点第一项 Edit Invoice")
        self.erp.click(rx, ry, wait=0.35)
        if keys_mod is not None:
            keys_mod.tap("esc", 0.25)
        # 2026-11-29 实测：ERP 忙时右键菜单延迟弹出，盲点 (rx+100, ry+22) 落空，菜单反而在点击处弹开、一直挂着。
        # 菜单第二项是红色「Cancel VAT Purchase (Issue Debit Note)」，绝不能盲点：先等菜单真的出现，再按菜单实际位置点第一项。
        menu = None
        for attempt in range(1, 4):
            if keys_mod is not None and hasattr(keys_mod, "right_click"):
                keys_mod.right_click(rx, ry, 0.3)
            else:
                _right_click(rx, ry, wait=0.3)
            menu = _wait_context_menu(self.erp, seconds=8.0)
            if menu is not None:
                break
            self.log(f"[寻票] 第 {attempt} 次右键后 8s 未见右键菜单，按 Esc 后重试")
            if keys_mod is not None:
                keys_mod.tap("esc", 0.5)
            # 2026-11-30 06:07 实测：数据库断线时右键无菜单，Register 上按 Esc 会弹「Close the application?」
            # 挡住后续右键。每次重试前清一遍弹窗（确认框只点 Cancel、Database Error 点确定）。
            dismiss_erp_popups(self.erp, self.log)
        if menu is None:
            return LocateResult(False, vno, None, "连续 3 次右键都没弹出菜单（ERP 无响应），未打开凭证")
        ml, mt, mr, mb = menu
        ex, ey = ml + ox, mt + oy
        self.log(f"[寻票] 右键菜单在 ({ml},{mt})-({mr},{mb})，点第一项 Edit Invoice ({ex}, {ey})")
        if keys_mod is not None and hasattr(keys_mod, "click"):
            keys_mod.click(ex, ey, 1.0)
        else:
            self.erp.click(ex, ey, wait=1.0)

        # 4. 等待 VAT Purchase Edit Form 就绪
        t_click = time.time()
        deadline = t_click + wait_form_seconds
        form = None
        dismiss_cost = 0.0
        polls = 0
        while time.time() < deadline:
            t0 = time.time()
            dismiss_erp_popups(self.erp, self.log)
            dismiss_cost += time.time() - t0
            polls += 1
            form = self.erp.find("VAT Purchase Edit Form")
            if form is not None:
                break
            time.sleep(1.0)
        if form is None:
            # 单次清弹窗可能耗时较长、刚好越过截止时间：退出前再找一次（2026-11-29 实测 019218 第 181.8s 出现却判超时）
            form = self.erp.find("VAT Purchase Edit Form")
        self.log(
            f"[计时] {vno} 点 Edit Invoice 后 {time.time() - t_click:.1f}s 表单出现"
            f"（轮询 {polls} 次，其中清弹窗共 {dismiss_cost:.1f}s）"
        )

        if form is None:
            return LocateResult(False, vno, None, f"右键 Edit Invoice 打开 {vno} 超时（{wait_form_seconds:.0f}s）")

        self.erp.activate(form, maximize=True)
        time.sleep(3.0)
        return LocateResult(True, vno, form, f"已通过 Edit Invoice 打开凭证 {vno}")

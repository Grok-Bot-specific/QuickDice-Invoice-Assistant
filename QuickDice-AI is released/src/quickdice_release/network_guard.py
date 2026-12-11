"""网络、Radmin LAN 在线检查与 ERP 弹窗/空白表单恢复守护。

用户明确要求：
- 如果 Register 表单内是空白，说明网络出问题了：
  1. 先检查本地网络状态（是否断网或不稳定）；
  2. 检查后台进程，确认 Radmin LAN 是否在线；
  3. 点击 Show Records 刷新表单；
  4. 刷新可能多次失败，设置上限重试 15 次：
     - 弹出 Database Error（Unable to connect to the SQL Server）点「确定」；
     - 弹出 Confirm（Close the application?）只能点击「Cancel」，绝不点「Close」。
"""
from __future__ import annotations
from .winutil import window_text as _safe_text

import ctypes
from dataclasses import dataclass
import socket
import subprocess
import time
from typing import Callable

# 1920x1080 DPI 125% 坐标基线（Ribbon 展开时默认 y=365；Ribbon 收起时由 find_show_records_pos 动态定位）
SHOW_RECORDS_BTN = (580, 365)
CONFIRM_CANCEL_BTN = (1036, 569)  # Confirm / Close the application? 的 Cancel 按钮


def find_show_records_pos() -> tuple[int, int]:
    """动态定位 VAT Purchase Register 的 Show Records 按钮中心（自动兼容顶栏 Ribbon 展开与收起）。"""
    try:
        from PIL import ImageGrab

        # 左侧绿色 VAT Purchase Register 磁贴固定在 x=60..240，顶部 y=30..360
        img = ImageGrab.grab(bbox=(60, 30, 240, 360)).convert("RGB")
        px = img.load()
        max_green_y = -1
        for y in range(img.height - 1, -1, -2):
            hits = 0
            for x in range(0, img.width, 6):
                r, g, b = px[x, y]
                if g >= 120 and (g - r) >= 35 and b >= 80:
                    hits += 1
            if hits >= 8:
                max_green_y = 30 + y
                break
        if max_green_y > 80:
            # Show Records 按钮固定位于绿色磁贴底边下方约 32px 处
            return (SHOW_RECORDS_BTN[0], max_green_y + 32)
    except Exception:
        pass
    return SHOW_RECORDS_BTN


@dataclass(frozen=True)
class NetworkDiagnosis:
    local_network_ok: bool
    radmin_process_running: bool
    radmin_interface_up: bool
    detail: str

    @property
    def healthy(self) -> bool:
        return self.local_network_ok and self.radmin_process_running


def check_local_network(host: str = "223.5.5.5", port: int = 53, timeout: float = 2.5) -> bool:
    """快速探测本机网络是否连通。"""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def check_radmin_lan_online() -> tuple[bool, bool, str]:
    """检查后台 Radmin LAN 进程与虚拟网卡（26.x.x.x）是否在线。"""
    proc_running = False
    iface_up = False
    notes: list[str] = []

    try:
        out = subprocess.check_output(
            ["tasklist", "/NH"],
            text=True,
            encoding="gbk",
            errors="ignore",
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        lower = out.lower()
        for name in ("rvcontrolsvc.exe", "radminvpn.exe", "radminlan.exe", "radmin"):
            if name in lower:
                proc_running = True
                break
        notes.append("Radmin 进程在线" if proc_running else "未检测到 Radmin 后台进程")
    except Exception as exc:
        notes.append(f"进程检查失败({exc})")

    try:
        ip_out = subprocess.check_output(
            ["ipconfig"],
            text=True,
            encoding="gbk",
            errors="ignore",
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        # Radmin LAN 默认分配 26.x.x.x 网段（如用户截图 26.130.3.1）
        if "26." in ip_out:
            iface_up = True
            notes.append("检测到 Radmin 26.x 网段")
        else:
            notes.append("未检测到 Radmin 26.x 网段")
    except Exception:
        pass

    return proc_running, iface_up, "；".join(notes)


def find_radmin_executable() -> str:
    """自扫描本机 Radmin LAN / Radmin VPN 可执行文件或快捷方式（不写死路径）。"""
    import os
    from pathlib import Path

    candidates = [
        Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)")) / "Radmin VPN" / "RvGUI.exe",
        Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Radmin VPN" / "RvGUI.exe",
        Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)")) / "Radmin LAN" / "RvGUI.exe",
        Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Radmin LAN" / "RvGUI.exe",
        Path("C:/Users/Public/Desktop/Radmin VPN.lnk"),
        Path("C:/Users/Public/Desktop/Radmin LAN.lnk"),
        Path.home() / "Desktop" / "Radmin VPN.lnk",
        Path.home() / "Desktop" / "Radmin LAN.lnk",
    ]
    for p in candidates:
        if p.is_file():
            return str(p)
    return ""


def _bring_window_to_front(title_keyword: str, maximize: bool = False) -> bool:
    """用 Win32 查找标题包含关键字的窗口并切到前台（不最小化/不收起）。"""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]

    found: list[int] = []
    kw = title_keyword.lower()

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd, _lparam):
        length = user32.GetWindowTextLengthW(hwnd)
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            if kw in buf.value.lower():
                cls = ctypes.create_unicode_buffer(64)
                user32.GetClassNameW(wintypes.HWND(hwnd), cls, 64)
                if cls.value == "CabinetWClass":  # 资源管理器正好打开着同名文件夹，不是程序窗口
                    return True
                found.append(hwnd)
                return False
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    if not found:
        return False

    hwnd = found[0]
    SW_RESTORE = 9
    SW_MAXIMIZE = 3
    user32.ShowWindow(hwnd, SW_MAXIMIZE if maximize else SW_RESTORE)
    user32.SetForegroundWindow(hwnd)
    return True


def ensure_radmin_lan_started(
    erp_entry_mod=None,
    log_fn: Callable[[str], None] | None = None,
) -> NetworkDiagnosis:
    """开工前必须把 Radmin LAN 切到前台（不收起），再把 VAT Purchase Register 切回前台。

    用户实测：Radmin LAN 缩在后台容易断连，必须先唤到前台保持展开，再切回 ERP。
    """
    import os

    # 1. 先尝试把已有的 Radmin 窗口唤到前台（不收起）
    radmin_shown = _bring_window_to_front("Radmin", maximize=False)
    if not radmin_shown:
        exe = find_radmin_executable()
        if exe:
            try:
                if log_fn:
                    log_fn(f"[开工前检查] 正在启动 Radmin LAN 并切到前台：{exe}")
                os.startfile(exe)
                for _ in range(10):
                    time.sleep(0.5)
                    if _bring_window_to_front("Radmin", maximize=False):
                        radmin_shown = True
                        break
            except Exception as exc:
                if log_fn:
                    log_fn(f"[开工前检查] 启动 Radmin LAN 失败：{exc}")

    if radmin_shown:
        if log_fn:
            log_fn("[开工前检查] Radmin LAN 已切换到前台（保持不收起）。")
        time.sleep(1.0)
    elif log_fn:
        log_fn("[开工前检查] 未找到 Radmin LAN 窗口，请确认是否已安装/打开。")

    # 2. 再把 VAT Purchase Register 切换回前台
    erp_front = False
    if erp_entry_mod is not None:
        try:
            reg = erp_entry_mod.find("VAT Purchase Register")
            if reg is not None:
                erp_entry_mod.activate(reg, maximize=True)
                erp_front = True
        except Exception:
            pass
    if not erp_front:
        erp_front = _bring_window_to_front("VAT Purchase Register", maximize=True)

    if log_fn:
        if erp_front:
            log_fn("[开工前检查] 已将 VAT Purchase Register 切换回前台。")
        else:
            log_fn("[开工前检查] 未检测到 VAT Purchase Register 窗口，请确认 ERP 已停在该页。")

    diag = diagnose_network()
    if log_fn:
        log_fn(f"[开工前检查] {diag.detail}")
    return diag


def diagnose_network() -> NetworkDiagnosis:
    net_ok = check_local_network()
    proc_ok, iface_ok, radmin_note = check_radmin_lan_online()
    net_note = "本机网络正常" if net_ok else "本机网络异常/断网"
    return NetworkDiagnosis(
        local_network_ok=net_ok,
        radmin_process_running=proc_ok,
        radmin_interface_up=iface_ok,
        detail=f"{net_note}；{radmin_note}",
    )


def _force_dismiss_stuck_error_dialogs(log_fn: Callable[[str], None] | None = None) -> list[str]:
    """用 Win32 WM_COMMAND(IDOK)/BM_CLICK 强制关闭卡在后台的 #32770 错误提示框（即使被遮挡也能关掉）。"""
    handled: list[str] = []
    try:
        import win32con
        import win32gui

        safe_markers = (
            "error on retrieving",
            "database error",
            "connection",
            "timeout",
            "updated successfully",
            "saved successfully",
            "network",
        )
        forbidden_markers = ("close the application", "exit", "delete", "cancel vat")

        targets: list[tuple[int, str]] = []

        def _enum_cb(hwnd, _):
            try:
                if not win32gui.IsWindowVisible(hwnd):
                    return True
                if win32gui.GetClassName(hwnd) != "#32770":
                    return True
                texts = [_safe_text(hwnd) or ""]

                def _child_cb(chwnd, _c):
                    try:
                        t = _safe_text(chwnd) or ""
                        if t:
                            texts.append(t)
                    except Exception:
                        pass
                    return True

                win32gui.EnumChildWindows(hwnd, _child_cb, None)
                joined = " ".join(texts).strip()
                low = joined.lower()
                if any(bad in low for bad in forbidden_markers):
                    return True
                if any(ok in low for ok in safe_markers):
                    targets.append((hwnd, joined[:100]))
            except Exception:
                pass
            return True

        win32gui.EnumWindows(_enum_cb, None)
        for hwnd, summary in targets:
            try:
                # 先把弹窗拉到前台，再找 OK/确定 按钮发 BM_CLICK，同时兜底 WM_COMMAND(IDOK)
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
                try:
                    win32gui.SetForegroundWindow(hwnd)
                except Exception:
                    pass
                ok_btn = None

                def _find_ok(chwnd, _c):
                    nonlocal ok_btn
                    try:
                        if win32gui.GetClassName(chwnd) == "Button":
                            t = (_safe_text(chwnd) or "").strip().lower()
                            if t in ("ok", "确定", "&ok", "yes", "是") or win32gui.GetDlgCtrlID(chwnd) in (1, 2):
                                ok_btn = chwnd
                    except Exception:
                        pass
                    return True

                win32gui.EnumChildWindows(hwnd, _find_ok, None)
                if ok_btn is not None:
                    win32gui.PostMessage(ok_btn, 0x00F5, 0, 0)  # BM_CLICK
                else:
                    win32gui.PostMessage(hwnd, win32con.WM_COMMAND, 1, 0)  # IDOK
                time.sleep(0.4)
                if win32gui.IsWindow(hwnd):
                    win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
                    time.sleep(0.3)
                if not win32gui.IsWindow(hwnd):
                    handled.append(f"已强制关闭后台弹窗：{summary}")
            except Exception:
                pass
    except Exception:
        pass
    if handled and log_fn:
        for h in handled:
            log_fn(h)
    return handled


def close_document_viewer(erp_entry_mod, viewer=None, log_fn: Callable[[str], None] | None = None) -> bool:
    """关掉 Document Viewer：发 WM_CLOSE（erp_entry.close_form），不按坐标点 Close。

    2026-11-29 实测：查看器被编辑表单挡在后面时，点 Close 坐标 (535,992) 实际落在表单底栏
    「Add New Item/Service」上。Document Viewer 不带业务数据，WM_CLOSE 关闭是安全的（erp_entry.close_form 注释），
    实测 0.5s 关掉、表单不受影响。返回查看器是否已关闭。
    """
    if erp_entry_mod is None:
        return False
    if viewer is None:
        viewer = erp_entry_mod.find("Document Viewer")
    if viewer is None:
        return True
    close_fn = getattr(erp_entry_mod, "close_form", None)
    if callable(close_fn):
        try:
            close_fn(viewer)
        except Exception:
            pass
    for _ in range(20):
        if erp_entry_mod.find("Document Viewer") is None:
            return True
        time.sleep(0.5)
    if log_fn:
        log_fn("[警告] Document Viewer 发关闭消息 10s 后仍在，未用坐标硬点（防误点表单按钮）")
    return False


def close_detailed_register(erp_entry_mod, log_fn: Callable[[str], None] | None = None) -> bool:
    """关掉误开的「VAT Purchase Register with Details」报表窗口（发 WM_CLOSE，报表不带业务数据）。

    2026-11-30 实测：Back 坐标 (675,994) 在表单不在最前时落到 Register 底栏「Purchase Details」按钮上，
    打开这个报表并盖住整个 Register，后续寻票点击全会点在它上面。
    """
    try:
        import win32con
        import win32gui
    except Exception:
        return False
    hits: list[int] = []
    try:
        win32gui.EnumWindows(
            lambda h, acc: acc.append(h)
            if win32gui.IsWindowVisible(h) and "register with details" in (_safe_text(h) or "").lower()
            else None,
            hits,
        )
    except Exception:
        return False
    for h in hits:
        try:
            win32gui.PostMessage(h, win32con.WM_CLOSE, 0, 0)
            if log_fn:
                log_fn("[清场] 关掉误开的 VAT Purchase Register with Details 报表窗口")
        except Exception:
            continue
    if hits:
        time.sleep(1.5)
    return bool(hits)


def dismiss_titled_exception_dialog(erp_entry_mod, log_fn: Callable[[str], None] | None = None) -> bool:
    """识别标题是公司名（含「QuickDice ERP」）的「未经处理的异常」框，只点「继续」。

    erp_entry.dismiss_exception_dialogs 会跳过标题含 QuickDice ERP 的窗口（当成主窗口），
    2026-11-30 实测这种异常框挡住表单一直没人处理。认法同原版：同一窗口里同时有「继续」和「退出」按钮，子控件 ≤40。
    点完置 erp_entry.FORM_RELOAD = True，让发布流程放弃本单重开。绝不点「退出」（会关掉整个 ERP）。
    """
    try:
        import win32gui
        import win32process
    except Exception:
        return False
    pids_fn = getattr(erp_entry_mod, "erp_pids", None)
    pids = (pids_fn() if callable(pids_fn) else set()) or set()
    handled = False
    tops: list[int] = []
    win32gui.EnumWindows(lambda h, acc: acc.append(h) if win32gui.IsWindowVisible(h) else None, tops)
    for h in tops:
        try:
            if pids and win32process.GetWindowThreadProcessId(h)[1] not in pids:
                continue
            kids: list[int] = []
            win32gui.EnumChildWindows(h, lambda c, acc: acc.append(c), kids)
            if not kids or len(kids) > 40:
                continue
            labels = {c: (_safe_text(c) or "").strip() for c in kids}
            cont = [c for c, t in labels.items() if t.lower().startswith(("继续", "continue"))]
            quit_ = [c for c, t in labels.items() if t.lower().startswith(("退出", "quit"))]
            if not (cont and quit_):
                continue
            win32gui.SendMessage(cont[0], 0x00F5, 0, 0)  # BM_CLICK：只点「继续」
            time.sleep(1.0)
            if hasattr(erp_entry_mod, "FORM_RELOAD"):
                erp_entry_mod.FORM_RELOAD = True
            handled = True
            if log_fn:
                log_fn(f"[异常框] 「{(_safe_text(h) or '')[:30]}」未经处理的异常框：已点「继续」，本票按加载失败处理")
        except Exception:
            continue
    return handled


def _mark_untitled_erp_windows_checked(erp_entry_mod) -> None:
    """把 ERP 进程里无标题的可见顶层窗口加入 erp_entry._NOT_CONFIRM（跳过 UIA/OCR 识别确认框）。"""
    not_confirm = getattr(erp_entry_mod, "_NOT_CONFIRM", None)
    pids_fn = getattr(erp_entry_mod, "erp_pids", None)
    if not isinstance(not_confirm, set) or not callable(pids_fn):
        return
    try:
        import win32gui
        import win32process

        pids = pids_fn() or set()

        def _cb(hwnd, _):
            try:
                if hwnd in not_confirm or not win32gui.IsWindowVisible(hwnd):
                    return True
                if (_safe_text(hwnd) or "").strip():
                    return True
                _tid, pid = win32process.GetWindowThreadProcessId(hwnd)
                if not pids or pid in pids:
                    not_confirm.add(hwnd)
            except Exception:
                pass
            return True

        win32gui.EnumWindows(_cb, None)
    except Exception:
        pass


_LAST_DRAWN_CONFIRM_CHECK = 0.0


def dismiss_drawn_close_confirm(erp_entry_mod, log_fn: Callable[[str], None] | None = None) -> bool:
    """ERP 自绘的「Confirm / Close the application?」（Close / Cancel）→ 只点 Cancel，绝不点 Close。

    2026-11-30 06:09 实测：它画在一个早已存在的无标题全屏窗口里，没有子控件，UIA 也看不到；
    按窗口句柄缓存「看过不是确认框」会把它漏掉，ERP 一直被挡住。这里不看缓存，
    只对每个无标题宽窗口的中间横条做一次小范围 OCR（同时认出 Close the application 和 Cancel 才点）。
    """
    global _LAST_DRAWN_CONFIRM_CHECK
    pids_fn = getattr(erp_entry_mod, "erp_pids", None)
    ocr_fn = getattr(erp_entry_mod, "_ocr_engine", None)
    if not callable(pids_fn) or not callable(ocr_fn):
        return False
    # 限频：清弹窗每张票要调很多次，OCR 每次 1~3s；确认框不急，最多 15s 查一次
    now = time.time()
    if now - _LAST_DRAWN_CONFIRM_CHECK < 15.0:
        return False
    _LAST_DRAWN_CONFIRM_CHECK = now
    try:
        import win32gui
        import win32process
        from PIL import ImageGrab

        engine = ocr_fn()
        if engine is None:
            return False
        pids = pids_fn() or set()
        cands: list[tuple[int, int, int, int]] = []

        def _cb(hwnd, _):
            try:
                if not win32gui.IsWindowVisible(hwnd) or (_safe_text(hwnd) or "").strip():
                    return True
                _tid, pid = win32process.GetWindowThreadProcessId(hwnd)
                if pids and pid not in pids:
                    return True
                r = win32gui.GetWindowRect(hwnd)
                if r[2] - r[0] >= 1000 and r[3] - r[1] >= 500:
                    cands.append(r)
            except Exception:
                pass
            return True

        win32gui.EnumWindows(_cb, None)
        seen: set[tuple[int, int, int, int]] = set()
        for r in cands:
            if r in seen:
                continue
            seen.add(r)
            w, h = r[2] - r[0], r[3] - r[1]
            band = (r[0] + w // 4, r[1] + int(h * 0.35), r[2] - w // 4, r[1] + int(h * 0.65))
            img = ImageGrab.grab(bbox=band, all_screens=True).convert("RGB")
            tokens = engine.recognize(img, 1)
            texts = [((t.text or "").strip(), t.box) for t in tokens]
            if not any("close the application" in tx.lower() for tx, _ in texts):
                continue
            for tx, box in texts:
                if tx.lower() == "cancel":
                    x0, y0, x1, y1 = box
                    cx = band[0] + int((x0 + x1) / 2 * img.width)
                    cy = band[1] + int((y0 + y1) / 2 * img.height)
                    if log_fn:
                        log_fn(f"[安全拦截] ERP 弹出「Close the application?」确认框，只点 Cancel ({cx}, {cy})，绝不点 Close")
                    erp_entry_mod.click(cx, cy)
                    time.sleep(1.0)
                    return True
    except Exception:
        return False
    return False


def dismiss_erp_popups(erp_entry_mod=None, log_fn: Callable[[str], None] | None = None) -> list[str]:
    """清理 Database Error（点确定）与 Confirm/Close the application?（只点 Cancel）。"""
    handled: list[str] = []
    if erp_entry_mod is None:
        return handled

    # 1. 优先处理 Confirm / Close the application?（绝不点 Close，只能点 Cancel）
    # 提速：ERP 加载表单时会冒出无标题的全屏遮罩窗口，dismiss_close_app_confirm 会对每个新遮罩做
    # UIA 全树枚举 + 整屏 OCR（2026-11-29 实测单次 154s）。无标题窗口先登记为「已查过不是确认框」，
    # 它仍会做便宜的 Win32 子控件文字检查（Close the application + Cancel），只跳过昂贵的 UIA/OCR。
    _mark_untitled_erp_windows_checked(erp_entry_mod)
    dismiss_close = getattr(erp_entry_mod, "dismiss_close_app_confirm", None)
    if callable(dismiss_close):
        try:
            if dismiss_close():
                handled.append("已点击 Confirm 弹窗的 Cancel")
        except Exception:
            pass
    # 1.1 自绘确认框在早已存在的无标题窗口里画出时，上面的句柄缓存会漏掉：小范围 OCR 再查一次
    if not handled and dismiss_drawn_close_confirm(erp_entry_mod, log_fn):
        handled.append("已点击 Close the application? 确认框的 Cancel")

    # 2. 处理「未经处理的异常」框（只点继续）
    dismiss_exc = getattr(erp_entry_mod, "dismiss_exception_dialogs", None)
    if callable(dismiss_exc):
        try:
            if dismiss_exc():
                handled.append("已点击异常框的继续")
        except Exception:
            pass

    # 2.2 标题是公司名的异常框（原版认不出）：只点继续
    if dismiss_titled_exception_dialog(erp_entry_mod, log_fn):
        handled.append("已点击公司名标题异常框的继续")

    # 2.3 误开的 Register with Details 报表：关掉，免得盖住 Register
    close_detailed_register(erp_entry_mod, log_fn)

    # 2.5 先用 Win32 直接强制关掉可能卡在后台的 #32770 错误提示框（避免被遮挡点不到而死循环）
    handled.extend(_force_dismiss_stuck_error_dialogs(log_fn=None))

    # 3. 清理标准 #32770 Database Error 弹窗（点确定）
    drain = getattr(erp_entry_mod, "drain_dialogs", None)
    if callable(drain):
        try:
            msgs = drain("核对网络恢复") or []
            for m in msgs:
                handled.append(f"已清弹窗：{m}")
        except Exception:
            pass

    if handled and log_fn:
        for h in handled:
            log_fn(h)
    return handled


def recover_blank_register(
    erp_entry_mod,
    is_grid_populated: Callable[[], bool],
    max_retries: int = 15,
    log_fn: Callable[[str], None] | None = None,
    bridge=None,
    output_dir=None,
    erp_user_id: str = "",
    erp_password: str = "",
) -> tuple[bool, str]:
    """Register 列表空白时的标准恢复流程：查网 → 查 Radmin LAN → 点 Show Records；连续无反馈时立刻唤起 AI 截屏巡护介入。"""
    def _log(msg: str) -> None:
        if log_fn:
            log_fn(msg)

    diag = diagnose_network()
    _log(f"[网络检查] {diag.detail}")

    for attempt in range(1, max_retries + 1):
        dismiss_erp_popups(erp_entry_mod, log_fn)
        if is_grid_populated():
            _log(f"[恢复成功] Register 列表已有数据（第 {attempt} 次检查）")
            return True, "Register 列表已恢复"

        # 连续 2 次点击无反馈 → 立刻让 AI 巡护截屏介入排查（弹窗残留 / 遮挡 / 掉线 / 切页），不再盲点！
        if attempt >= 2 and attempt % 2 == 0 and bridge is not None:
            _log(f"[AI巡护介入] 连续 {attempt - 1} 次点击 Show Records 无反馈，立即让 AI 截屏排查弹窗/残留窗口/网络异常...")
            ai_patrol_recover_register(
                erp_entry_mod,
                bridge,
                output_dir=output_dir,
                log_fn=log_fn,
                max_rounds=2,
                erp_user_id=erp_user_id,
                erp_password=erp_password,
                force_visual_check=True,
            )
            dismiss_erp_popups(erp_entry_mod, log_fn)
            if is_grid_populated():
                _log(f"[恢复成功] AI 巡护介入清障后，Register 列表已恢复！")
                return True, "AI 巡护清障恢复"

        if attempt > 1 and attempt % 3 == 0:
            # 每 3 次失败先拉起 Radmin LAN 到前台再切回 Register，确保隧道不断连
            ensure_radmin_lan_started(erp_entry_mod=erp_entry_mod, log_fn=log_fn)
            diag = diagnose_network()
            _log(f"[第 {attempt}/{max_retries} 次网络复查] {diag.detail}")

        btn_x, btn_y = find_show_records_pos()
        _log(f"[刷新表单] 第 {attempt}/{max_retries} 次点击 Show Records ({btn_x}, {btn_y})...")
        if erp_entry_mod is not None:
            click_fn = getattr(erp_entry_mod, "click", None)
            if callable(click_fn):
                click_fn(btn_x, btn_y, wait=1.5)
        # 弱网环境下 Show Records 加载可能需 6~10 秒，轮询清弹窗并检测列表是否刷出
        for _ in range(8):
            time.sleep(1.0)
            dismiss_erp_popups(erp_entry_mod, log_fn)
            if is_grid_populated():
                _log(f"[恢复成功] 第 {attempt} 次点击 Show Records 后列表已加载")
                return True, f"第 {attempt} 次刷新恢复"

    return False, f"连续刷新 Show Records {max_retries} 次仍失败（{diag.detail}）"


# 1920x1080 兜底坐标：顶栏「VAT Modules」页签与下方「VAT Purchase Register」图标
VAT_MODULES_TAB_POS = (125, 48)
VAT_PURCHASE_REG_ICON_POS = (255, 110)


def close_lingering_erp_modals(erp_entry_mod, log_fn: Callable[[str], None] | None = None, close_edit_form: bool = False) -> bool:
    """安全清理滞留在前台的 ERP 子窗口（Ledger Account / Document Viewer，可选 Edit Form）。
    绝不关闭 QuickDice ERP 主窗口。
    """
    if erp_entry_mod is None:
        return False
    did_any = False

    def _log(msg: str) -> None:
        if log_fn:
            log_fn(msg)

    # 1. 先关 Create / Edit Ledger Account 模态弹窗（它会阻塞整个 Edit Form）
    try:
        lw = erp_entry_mod.find("Ledger Account")
        if lw is not None:
            _log("[清场] 检测到滞留的 Create / Edit Ledger Account 弹窗，正在关闭...")
            did_any = True
            if hasattr(erp_entry_mod, "_click_ledger_button"):
                erp_entry_mod._click_ledger_button(lw, "Close")
                if hasattr(erp_entry_mod, "_wait_ledger_closed"):
                    erp_entry_mod._wait_ledger_closed(seconds=15)
            else:
                erp_entry_mod.activate(lw)
                time.sleep(0.3)
                ctypes.windll.user32.keybd_event(0x1B, 0, 0, 0)
                ctypes.windll.user32.keybd_event(0x1B, 0, 2, 0)
                time.sleep(1.0)
            dismiss_erp_popups(erp_entry_mod, log_fn)
    except Exception:
        pass

    # 2. 再关 Document Viewer 附件弹窗
    try:
        dv = erp_entry_mod.find("Document Viewer")
        if dv is not None:
            _log("[清场] 检测到滞留的 Document Viewer，发关闭消息关掉...")
            did_any = True
            close_document_viewer(erp_entry_mod, dv, log_fn)
            dismiss_erp_popups(erp_entry_mod, log_fn)
    except Exception:
        pass

    # 3. 可选：关闭滞留的 VAT Purchase Edit Form（点 Back，不保存）
    if close_edit_form:
        try:
            ef = erp_entry_mod.find("VAT Purchase Edit Form")
            if ef is not None and hasattr(erp_entry_mod, "discard_form"):
                _log("[AI巡护] 发现滞留的 Edit Form，调用 Back 关闭返回 Register")
                did_any = True
                # 必须点 Back（discard_form）：close_form 发 WM_CLOSE 会被 ERP 当成保存
                erp_entry_mod.discard_form(ef)
                time.sleep(2.0)
                dismiss_erp_popups(erp_entry_mod, log_fn)
        except Exception:
            pass

    return did_any


def _type_into_focused_box(erp_entry_mod, text: str) -> None:
    """将纯文本安全填入当前聚焦输入框（先 Ctrl+A 全选，再粘贴，避免输入法干扰）。"""
    val = str(text or "")
    # Ctrl+A 全选清空
    user32 = ctypes.windll.user32
    VK_CONTROL, VK_A, VK_V = 0x11, 0x41, 0x56
    user32.keybd_event(VK_CONTROL, 0, 0, 0)
    user32.keybd_event(VK_A, 0, 0, 0)
    user32.keybd_event(VK_A, 0, 2, 0)
    user32.keybd_event(VK_CONTROL, 0, 2, 0)
    time.sleep(0.15)
    # 优先复用 erp_entry.keys.paste；否则走 win32clipboard + Ctrl+V
    keys_mod = getattr(erp_entry_mod, "keys", None)
    paste_fn = getattr(keys_mod, "paste", None) if keys_mod is not None else None
    if callable(paste_fn):
        paste_fn(val)
        time.sleep(0.25)
        return
    try:
        import win32clipboard
        import win32con

        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, val)
        finally:
            win32clipboard.CloseClipboard()
        user32.keybd_event(VK_CONTROL, 0, 0, 0)
        user32.keybd_event(VK_V, 0, 0, 0)
        user32.keybd_event(VK_V, 0, 2, 0)
        user32.keybd_event(VK_CONTROL, 0, 2, 0)
        time.sleep(0.25)
    except Exception:
        pass


def kill_hung_quickdice_erp(log_fn: Callable[[str], None] | None = None) -> None:
    """强制结束卡死/无响应的 QuickDice ERP 进程（绝不误杀 python/QuickDice AI Inspect 自身）。"""
    ps = (
        # 只认 ERP.exe。以前按窗口标题找，会连打开着「QuickDice ERP Solutions」文件夹的资源管理器一起杀掉
        "Get-Process -Name ERP -ErrorAction SilentlyContinue | Stop-Process -Force"
    )
    try:
        if log_fn:
            log_fn("[重拉ERP] 正在结束卡死的 QuickDice ERP 进程...")
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True,
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        time.sleep(3.0)
    except Exception as exc:
        if log_fn:
            log_fn(f"[重拉ERP] 结束旧进程异常（忽略继续）：{exc}")


def relaunch_quickdice_erp_and_login(
    erp_entry_mod,
    bridge,
    output_dir=None,
    log_fn: Callable[[str], None] | None = None,
    erp_user_id: str = "",
    erp_password: str = "",
) -> bool:
    """强杀卡死的 QuickDice ERP → 从桌面重新启动 → AI 巡护自动选 Online Version/Proceed → 填账号密码登录 → 切回 Register → 筛选申报月份。"""
    kill_hung_quickdice_erp(log_fn=log_fn)
    launched = _launch_quickdice_erp_from_desktop(log_fn=log_fn)
    if not launched:
        if log_fn:
            log_fn("[重拉ERP] 未在桌面找到 QuickDice ERP 快捷方式")
        return False
    # 留足 8 轮巡护：Company Validator → Login → VAT Modules → VAT Purchase Register → 自动筛选申报月份
    return ai_patrol_recover_register(
        erp_entry_mod,
        bridge,
        output_dir=output_dir,
        log_fn=log_fn,
        max_rounds=8,
        erp_user_id=erp_user_id,
        erp_password=erp_password,
        force_visual_check=True,
    )


def _launch_quickdice_erp_from_desktop(log_fn: Callable[[str], None] | None = None) -> bool:
    """ERP 完全关闭 / 闪退时重新启动它。"""
    import os

    for item in erp_shortcuts():
        try:
            if log_fn:
                log_fn(f"[AI巡护] 正在启动 QuickDice ERP：{item.name}")
            os.startfile(str(item))
            time.sleep(8.0)
            return True
        except OSError:
            continue
    return False


def erp_shortcuts(dirs: list | None = None) -> list:
    """ERP 的启动入口：先找它自己的 ClickOnce 入口，再找桌面上确实指向 ERP 的快捷方式。

    不按名字猜：本套程序的启动器名字里也有 QuickDice，用户还可能给它改名，按名字会误开成启动器（2026-12-03）。
    """
    import os
    from pathlib import Path

    if dirs is None:
        menu = Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs"
        dirs = [menu, Path.home() / "Desktop", Path("C:/Users/Public/Desktop")]
    dirs = [d for d in dirs if d.is_dir()]
    found = [p for d in dirs for p in sorted(d.rglob("*.appref-ms") if "Start Menu" in str(d) else d.glob("*.appref-ms"))
             if "quickdice" in p.name.lower()]
    for d in dirs:
        for p in sorted(d.glob("*.lnk")):
            target = _shortcut_target(p).lower()
            if target.endswith("\\erp.exe") or (target.endswith(".appref-ms") and "quickdice" in target):
                found.append(p)
    return found


def _shortcut_target(path) -> str:
    try:
        import pythoncom
        from win32com.shell import shell

        pythoncom.CoInitialize()
        link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink)
        link.QueryInterface(pythoncom.IID_IPersistFile).Load(str(path))
        return link.GetPath(0)[0] or ""
    except Exception:
        return ""


def target_month_range(month: str = "") -> tuple[str, str]:
    """申报月份（2026-11）→ ERP 筛选框要的首日、末日（01-11-2026、30-11-2026）；没填用当前月。

    只认数字月份：粘 01-Nov-2026 会把日期框清空（2026-12-04 实测）。
    """
    import calendar
    from datetime import date

    try:
        year, mon = (int(x) for x in month.strip().split("-")[:2])
        date(year, mon, 1)
    except ValueError:
        year, mon = date.today().year, date.today().month
    return f"01-{mon:02d}-{year}", f"{calendar.monthrange(year, mon)[1]:02d}-{mon:02d}-{year}"


def _set_register_month(erp_entry_mod, log_fn: Callable[[str], None] | None = None) -> None:
    """重新登录后把 VAT Purchase Register 顶部筛选日期设为申报月份，并点击 Show Records。"""
    try:
        from .config import load_config

        first, last = target_month_range(load_config().target_month)
        sx, sy = find_show_records_pos()
        # 实测 1920x1080 布局：Show Records 在 x≈580, y=sy；两个日期框在其左侧同水平线上
        from_pos = (130, sy)
        to_pos = (355, sy)
        if log_fn:
            log_fn(f"[AI巡护] 重新登录后设置筛选日期 {first} ~ {last} 并点击 Show Records ({sx}, {sy})")
        erp_entry_mod.click(from_pos[0], from_pos[1], wait=0.4)
        _type_into_focused_box(erp_entry_mod, first)
        time.sleep(0.3)
        erp_entry_mod.click(to_pos[0], to_pos[1], wait=0.4)
        _type_into_focused_box(erp_entry_mod, last)
        time.sleep(0.3)
        erp_entry_mod.click(sx, sy, wait=2.0)
        time.sleep(5.0)
        dismiss_erp_popups(erp_entry_mod, log_fn)
    except Exception as exc:
        if log_fn:
            log_fn(f"[AI巡护] 设置筛选日期异常：{exc}")


def _click_company_validator_online_and_proceed(erp_entry_mod, log_fn: Callable[[str], None] | None = None) -> bool:
    """精准定位 Company Validator 窗口矩形，按比例点击 Online Version (34%, 69%) 与 Proceed (85%, 91%)。"""
    try:
        import win32con
        import win32gui

        target_hwnd = None

        def _cb(hwnd, _):
            nonlocal target_hwnd
            if not win32gui.IsWindowVisible(hwnd):
                return True
            t = (_safe_text(hwnd) or "").lower()
            if "company validator" in t:
                target_hwnd = hwnd
                return False
            return True

        win32gui.EnumWindows(_cb, None)
        if target_hwnd is None:
            return False
        win32gui.ShowWindow(target_hwnd, win32con.SW_RESTORE)
        try:
            win32gui.SetForegroundWindow(target_hwnd)
        except Exception:
            pass
        time.sleep(0.4)
        l, t, r, b = win32gui.GetWindowRect(target_hwnd)
        w, h = max(1, r - l), max(1, b - t)
        online_pos = (l + int(w * 0.34), t + int(h * 0.69))
        proceed_pos = (l + int(w * 0.85), t + int(h * 0.91))
        if log_fn:
            log_fn(f"[AI巡护] 精准定位 Company Validator ({l},{t},{r},{b}) → 点击 Online Version {online_pos} → Proceed {proceed_pos}")
        erp_entry_mod.click(online_pos[0], online_pos[1], wait=0.8)
        erp_entry_mod.click(proceed_pos[0], proceed_pos[1], wait=1.5)
        return True
    except Exception:
        return False


def ai_patrol_recover_register(
    erp_entry_mod,
    bridge,
    output_dir=None,
    log_fn: Callable[[str], None] | None = None,
    max_rounds: int = 6,
    erp_user_id: str = "",
    erp_password: str = "",
    force_visual_check: bool = False,
) -> bool:
    """AI 巡护：当检测不到 VAT Purchase Register 窗口时，截全屏让 AI 诊断并安全切回/自动重登。"""
    from datetime import datetime
    from pathlib import Path
    from .ai_reader import ai_patrol_diagnose_screen
    from .config import load_config

    def _log(msg: str) -> None:
        if log_fn:
            log_fn(msg)

    if erp_entry_mod is None or bridge is None:
        return False

    # 若未传入账号密码，实时回读 inspect-config.json
    if not (erp_user_id or "").strip() or not (erp_password or ""):
        try:
            live_cfg = load_config()
            erp_user_id = erp_user_id or live_cfg.erp_user_id
            erp_password = erp_password or live_cfg.erp_password
        except Exception:
            pass

    # 先清理可能阻塞父窗口的模态子窗（Ledger Account / Document Viewer）
    close_lingering_erp_modals(erp_entry_mod, log_fn=log_fn, close_edit_form=False)

    # 先尝试把 QuickDice ERP 主窗口唤回前台，避免被桌面端或别的窗口遮挡
    _bring_window_to_front("QuickDice ERP", maximize=True)
    time.sleep(0.8)

    forbidden_labels = ("close", "quit", "退出", "cancel vat", "delete", "删除", "offline")
    did_fresh_login = False
    tried_launch = False

    def _norm_to_px(item: dict, sw: int, sh: int) -> tuple[int, int] | None:
        try:
            xn = float(item.get("x_norm"))
            yn = float(item.get("y_norm"))
        except (TypeError, ValueError):
            return None
        if not (0 <= xn <= 1000 and 0 <= yn <= 1000):
            return None
        return int(xn / 1000.0 * sw), int(yn / 1000.0 * sh)

    for r in range(1, max_rounds + 1):
        dismiss_erp_popups(erp_entry_mod, log_fn)
        if not (force_visual_check and r == 1) and erp_entry_mod.find("VAT Purchase Register") is not None:
            _log(f"[AI巡护] 第 {r} 轮前已检测到 VAT Purchase Register，恢复成功")
            return True

        shot_path = None
        if output_dir is not None:
            ts = datetime.now().strftime("%Y%m%d-%H%M%S")
            shot_path = Path(output_dir) / "screens" / f"ai-patrol-{ts}-r{r}.png"

        try:
            diag, (sw, sh) = ai_patrol_diagnose_screen(bridge, save_path=shot_path)
        except Exception as exc:
            _log(f"[AI巡护] 第 {r}/{max_rounds} 轮截屏诊断异常：{exc}")
            time.sleep(2.0)
            continue

        state = str(diag.get("state") or "other").strip().lower()
        reason = str(diag.get("reason") or "").strip()
        clicks = diag.get("clicks") if isinstance(diag.get("clicks"), list) else []
        _log(f"[AI巡护] 第 {r}/{max_rounds} 轮诊断：state={state} | {reason}")

        if state == "erp_closed":
            if not tried_launch and (erp_user_id or "").strip() and (erp_password or ""):
                tried_launch = True
                if _launch_quickdice_erp_from_desktop(log_fn):
                    did_fresh_login = True
                    continue
            _log("[AI巡护] 确认 QuickDice ERP 未运行（已关闭/闪退），停止自动切页")
            return False

        if state == "erp_company_validator":
            # 公司验证窗口：优先用 Win32 GetWindowRect 按窗口精确比例点击 Online Version + Proceed
            did_click = _click_company_validator_online_and_proceed(erp_entry_mod, log_fn=log_fn)
            if not did_click:
                for item in clicks[:3]:
                    if not isinstance(item, dict):
                        continue
                    lbl = str(item.get("label") or "").strip()
                    low = lbl.lower()
                    if any(bad in low for bad in forbidden_labels):
                        _log(f"[AI巡护] 安全拦截：拒绝点击「{lbl}」")
                        continue
                    pos = _norm_to_px(item, sw, sh)
                    if pos is None:
                        continue
                    _log(f"[AI巡护] 公司验证自动操作：点击 {lbl or '按钮'} {pos}")
                    erp_entry_mod.click(pos[0], pos[1], wait=1.2)
                    did_click = True
            if did_click:
                time.sleep(6.0)
                dismiss_erp_popups(erp_entry_mod, log_fn)
                continue

        elif state == "erp_login_screen":
            uid = (erp_user_id or "").strip()
            pwd = erp_password or ""
            if not uid or not pwd:
                _log("[AI巡护] 检测到 ERP 用户登录界面，但未填写 UserID / Password，停止自动登录等待人工处理")
                return False
            # 实测 1920x1080 居中登录卡片精确比例兜底坐标（即使 AI 返回偏移坐标也能 100% 命中）
            uid_pos = (int(sw * 0.50), int(sh * 0.455))
            pwd_pos = (int(sw * 0.50), int(sh * 0.550))
            logon_pos = (int(sw * 0.61), int(sh * 0.660))
            _log(f"[AI巡护] 自动登录 ERP：填写 UserID ({uid}) {uid_pos} 与 Password (***) {pwd_pos}，并点击 Log On {logon_pos}")
            erp_entry_mod.click(uid_pos[0], uid_pos[1], wait=0.4)
            _type_into_focused_box(erp_entry_mod, uid)
            # 按 Tab 让 ERP 自动带出 User Name
            ctypes.windll.user32.keybd_event(0x09, 0, 0, 0)
            ctypes.windll.user32.keybd_event(0x09, 0, 2, 0)
            time.sleep(0.8)
            erp_entry_mod.click(pwd_pos[0], pwd_pos[1], wait=0.4)
            _type_into_focused_box(erp_entry_mod, pwd)
            time.sleep(0.4)
            erp_entry_mod.click(logon_pos[0], logon_pos[1], wait=2.0)
            did_fresh_login = True
            time.sleep(7.0)
            dismiss_erp_popups(erp_entry_mod, log_fn)
            continue

        elif state == "erp_behind_or_minimized":
            found_erp = _bring_window_to_front("QuickDice ERP", maximize=True)
            if not found_erp and not tried_launch and (erp_user_id or "").strip() and (erp_password or ""):
                _log("[AI巡护] 实测未找到任何 QuickDice ERP 进程窗口（ERP 已闪退/退出），立即从桌面重拉并自动登录...")
                tried_launch = True
                if _launch_quickdice_erp_from_desktop(log_fn):
                    did_fresh_login = True
                    continue
            time.sleep(1.5)
        elif state == "erp_edit_form_open":
            # 先关掉可能盖在 Edit Form 上面的 Ledger Account / Document Viewer，再 Back 关闭 Edit Form
            closed = close_lingering_erp_modals(erp_entry_mod, log_fn=log_fn, close_edit_form=True)
            if not closed and clicks:
                for item in clicks[:2]:
                    if not isinstance(item, dict):
                        continue
                    lbl = str(item.get("label") or "").strip()
                    low = lbl.lower()
                    if any(bad in low for bad in forbidden_labels):
                        continue
                    pos = _norm_to_px(item, sw, sh)
                    if pos is not None:
                        _log(f"[AI巡护] 尝试安全点击返回：{lbl or '目标'} {pos}")
                        erp_entry_mod.click(pos[0], pos[1], wait=1.5)
                        dismiss_erp_popups(erp_entry_mod, log_fn)
        elif clicks:
            # 如果 AI 已经看到 VAT Purchase Register 就在屏幕上，先 Esc 收起可能挡焦点的 Ribbon 菜单并点空白区聚焦
            if "vat purchase register" in reason.lower() and r >= 2:
                _log("[AI巡护] 屏幕已显示 VAT Purchase Register，尝试 Esc 收起顶栏并点击表单区重新聚焦")
                ctypes.windll.user32.keybd_event(0x1B, 0, 0, 0)
                ctypes.windll.user32.keybd_event(0x1B, 0, 2, 0)
                time.sleep(0.4)
                erp_entry_mod.click(500, 420, wait=1.0)
                dismiss_erp_popups(erp_entry_mod, log_fn)
            for item in clicks[:2]:
                if not isinstance(item, dict):
                    continue
                lbl = str(item.get("label") or "").strip()
                low = lbl.lower()
                if any(bad in low for bad in forbidden_labels):
                    _log(f"[AI巡护] 安全拦截：拒绝点击危险按钮「{lbl}」")
                    continue
                pos = _norm_to_px(item, sw, sh)
                if pos is None:
                    continue
                _log(f"[AI巡护] 执行安全点击：{lbl or '目标'} {pos}")
                erp_entry_mod.click(pos[0], pos[1], wait=1.5)
                dismiss_erp_popups(erp_entry_mod, log_fn)
        elif state == "erp_other_tab":
            # AI 认出在别的页签但未给坐标时，走实测兜底：先点 VAT Modules 再点 VAT Purchase Register
            _log(f"[AI巡护] 走兜底路径切回：VAT Modules {VAT_MODULES_TAB_POS} → VAT Purchase Register {VAT_PURCHASE_REG_ICON_POS}")
            erp_entry_mod.click(VAT_MODULES_TAB_POS[0], VAT_MODULES_TAB_POS[1], wait=1.5)
            erp_entry_mod.click(VAT_PURCHASE_REG_ICON_POS[0], VAT_PURCHASE_REG_ICON_POS[1], wait=2.0)

        # 等待最多 8 秒确认 VAT Purchase Register 回到前台
        for _ in range(8):
            dismiss_erp_popups(erp_entry_mod, log_fn)
            if erp_entry_mod.find("VAT Purchase Register") is not None:
                _log(f"[AI巡护] 第 {r} 轮巡护成功：已切回 VAT Purchase Register！")
                if did_fresh_login:
                    _set_register_month(erp_entry_mod, log_fn=log_fn)
                return True
            time.sleep(1.0)

    _log(f"[AI巡护] 连续 {max_rounds} 轮巡护仍未回到 VAT Purchase Register")
    return False

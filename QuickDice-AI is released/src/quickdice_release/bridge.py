"""复用桥接层：按需挂载 录票项目 QuickDice-AI-Project 的模块、识别产物与 API Key，并复用 inspect 的 PDF 识别缓存。"""
from __future__ import annotations
from .winutil import window_text as _safe_text

from dataclasses import dataclass
import os
import json
from pathlib import Path
import sys
from typing import Any


@dataclass(frozen=True)
class ReuseStatus:
    project_dir: Path
    src_available: bool
    scripts_available: bool
    data_dir: Path
    output_dir: Path


class QuickDiceBridge:
    """安全加载 QuickDice-AI-Project 的可复用模块与已有缓存。"""

    def __init__(self, project_dir: Path | str, inspect_dir: Path | str | None = None):
        self.project_dir = Path(project_dir)
        self.src_dir = self.project_dir / "src"
        self.scripts_dir = self.project_dir / "scripts"
        self.data_dir = self.project_dir / "data"
        self.output_dir = self.project_dir / "output"
        self.inspect_dir = Path(inspect_dir) if inspect_dir else None

    def status(self) -> ReuseStatus:
        return ReuseStatus(
            project_dir=self.project_dir,
            src_available=self.src_dir.is_dir(),
            scripts_available=self.scripts_dir.is_dir(),
            data_dir=self.data_dir,
            output_dir=self.output_dir,
        )

    def ensure_importable(self) -> bool:
        """把 QuickDice-AI-Project 的 src 与 scripts 挂到 sys.path。"""
        ok = False
        for d in (self.src_dir, self.scripts_dir):
            if d.is_dir():
                text = str(d)
                if text not in sys.path:
                    sys.path.insert(0, text)
                ok = True
        return ok

    def import_module(self, module_name: str) -> Any | None:
        self.ensure_importable()
        try:
            mod = __import__(module_name, fromlist=["*"])
        except Exception:
            return None
        if module_name == "erp_entry":
            _install_safe_win32gui(mod)
            _install_robust_find(mod)
            _install_safe_read_near(mod)
        return mod


    def load_entry_data(self) -> dict[str, dict]:
        """读取 QuickDice-AI-Project 已生成的 ERP-ENTRY-DATA.json（如有）。"""
        path = self.output_dir / "ERP-ENTRY-DATA.json"
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def find_shared_pdf_cache(self, pdf_sha: str) -> dict[str, Any] | None:
        """优先从 QuickDice-AI-inspect 的 pdf-cache 复用已识别的原发票 JSON，0 费用秒过。"""
        if not pdf_sha or self.inspect_dir is None:
            return None
        cache_file = self.inspect_dir / "output" / "pdf-cache" / f"{pdf_sha}.json"
        if not cache_file.is_file():
            return None
        try:
            data = json.loads(cache_file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def screen_problem(self) -> str:
        """屏幕分辨率 / 缩放不对时返回中文说明：点击位置是按固定屏幕标定的，不对就会点错按钮。"""
        mod = self.import_module("quickdice.erp.selfcheck")
        return mod.screen_problem() if mod is not None and hasattr(mod, "screen_problem") else ""

    def company_ids(self) -> list[str]:
        """录票数据库里已建的公司编号（按编号排序；读不到返回空列表）。"""
        import sqlite3

        db = self.data_dir / "quickdice.sqlite3"
        if not db.is_file():
            return []
        try:
            con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
            try:
                rows = con.execute("SELECT id FROM companies ORDER BY id").fetchall()
            finally:
                con.close()
            return [str(r[0]) for r in rows]
        except Exception:
            return []

    def default_company_id(self) -> str:
        """当前公司编号，不写死：环境变量 QUICKDICE_COMPANY_ID → 录票当前公司（须在数据库里存在）→ 数据库第一个公司。"""
        env = (os.environ.get("QUICKDICE_COMPANY_ID") or "").strip()
        if env:
            return env
        ids = self.company_ids()
        paths_mod = self.import_module("quickdice.paths")
        current = ""
        if paths_mod is not None and callable(getattr(paths_mod, "current_company_id", None)):
            try:
                current = str(paths_mod.current_company_id() or "").strip()
            except Exception:
                current = ""
        if current and (not ids or current in ids):
            return current
        return ids[0] if ids else current

    def ensure_company_env(self) -> str:
        """让录票模块（erp_entry 等）读到同一个公司编号；已设置的环境变量不覆盖。"""
        cid = self.default_company_id()
        if cid:
            os.environ.setdefault("QUICKDICE_COMPANY_ID", cid)
        return cid

    def get_api_key(self, provider: str = "gemini", company_id: str | None = None) -> str:
        """复用 QuickDice-AI-Project 在 Windows 凭据管理器中的 API Key。"""
        creds = self.import_module("quickdice.vision.credentials")
        if creds is None:
            return ""
        vault_cls = getattr(creds, "WindowsVault", None)
        if vault_cls is None:
            return ""
        cid = str(company_id) if company_id else self.default_company_id()
        try:
            return vault_cls(self.data_dir).get(cid, provider) or ""
        except Exception:
            return ""


class _SafeWin32gui:
    """转发 win32gui 的一切，只把 GetWindowText 换成不发消息的版本（防止与本程序界面线程互等卡死）。"""

    def __init__(self, real: Any):
        self._real = real

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)

    @staticmethod
    def GetWindowText(hwnd: Any) -> str:  # noqa: N802 - 与 win32gui 同名
        return _safe_text(hwnd)


def _install_safe_win32gui(erp_mod: Any) -> None:
    """erp_entry（不能改的复用项目）里多处枚举全部窗口再 GetWindowText，碰到本程序窗口有死锁风险，这里替换掉。"""
    real = getattr(erp_mod, "win32gui", None)
    if real is not None and not isinstance(real, _SafeWin32gui):
        erp_mod.win32gui = _SafeWin32gui(real)


def _install_safe_read_near(erp_mod: Any) -> None:
    """替换 erp_entry.read_near：只读本表单里「看得见」的输入框。

    原版先按屏幕坐标 WindowFromPoint 取最上层窗口；取不到（表单被别的窗口盖住 / 框还没加载）就退回
    遍历全部输入框，连另一页签上隐藏的框也算。2026-11-30 实测 019884/019886：第一页 (400,114) 退回后
    读到了 Other Details 页同位置隐藏的 Due Date（23-Nov），误判 11 月票整批熔断（Register 实为 24-Oct）。
    """
    original = getattr(erp_mod, "read_near", None)
    if original is None or getattr(original, "_safe_read_near", False):
        return

    import ctypes
    import time as _time

    user32 = ctypes.windll.user32

    def _wm_gettext(h: int) -> str:
        # ERP 输入框的内容不存在系统标题里（InternalGetWindowText 读出空），必须发 WM_GETTEXT 问 ERP。
        # 目标是 ERP 进程的控件、不是本程序窗口，且用 ctypes（会释放 GIL）+ 2 秒超时，不会互等卡死。
        from ctypes import wintypes

        buf = ctypes.create_unicode_buffer(1024)
        res = wintypes.DWORD()
        ok = user32.SendMessageTimeoutW(int(h), 0x000D, 1024, buf, 0x0002, 2000, ctypes.byref(res))  # WM_GETTEXT, SMTO_ABORTIFHUNG
        return buf.value if ok else ""

    def _edit_text_at(h: int) -> tuple[bool, str]:
        import win32gui

        for _ in range(4):
            if not h:
                return False, ""
            if "EDIT" in win32gui.GetClassName(h).upper():
                return True, _wm_gettext(h)
            h = win32gui.GetParent(h)
        return False, ""

    def read_near(win: Any, x: int, y: int) -> str:
        import win32gui

        handle = getattr(win, "handle", None)
        if not isinstance(handle, int) or not handle:
            return original(win, x, y)
        for attempt in range(3):
            h = win32gui.WindowFromPoint((int(x), int(y)))
            if h and user32.GetAncestor(h, 2) == handle:  # GA_ROOT：命中的确实是本表单
                found, text = _edit_text_at(h)
                if found and text.strip():
                    return text
                break
            # 被别的窗口盖住：把表单切到前台再看
            try:
                erp_mod.activate(win, maximize=True)
            except Exception:
                pass
            _time.sleep(0.5)
        # 兜底：只在本表单「可见」的输入框里找包含该点的
        kids: list[int] = []
        try:
            win32gui.EnumChildWindows(handle, lambda c, acc: acc.append(c), kids)
        except Exception:
            return ""
        hits: list[str] = []
        for c in kids:
            try:
                if "EDIT" not in win32gui.GetClassName(c).upper() or not user32.IsWindowVisible(c):
                    continue
                l, t, r, b = win32gui.GetWindowRect(c)
                if l <= x <= r and t <= y <= b:
                    txt = _wm_gettext(c)
                    if txt.strip():
                        hits.append(txt)
            except Exception:
                continue
        return hits[-1] if hits else ""

    read_near._safe_read_near = True  # type: ignore[attr-defined]
    erp_mod.read_near = read_near


def _install_robust_find(erp_mod: Any) -> None:
    """把 erp_entry.find 换成用 win32 GetWindowText 读顶层窗口标题的版本。

    2026-11-29 实测：ERP 忙（加载表单 / 附件）时 pywinauto 的 window_text() 给 ERP 发消息等不到回复、返回空，
    find("VAT Purchase Edit Form") 找不到明明开着的表单，导致切前台报错、误判无附件、点 X 误走 Back。
    GetWindowText 对其他进程的顶层窗口直接读系统缓存的标题，不依赖 ERP 响应。排除规则与原 find 完全一致。
    erp_entry 内部的 wait_for / safe_close 等也调用模块级 find，一并受益。
    """
    if getattr(erp_mod, "_release_robust_find", False):
        return
    try:
        import re as _re

        import win32gui
    except Exception:
        return
    orig_find = getattr(erp_mod, "find", None)
    hwnd_wrapper = getattr(erp_mod, "HwndWrapper", None)
    is_exc = getattr(erp_mod, "_is_exception_dialog", None)
    if orig_find is None or hwnd_wrapper is None:
        return

    def find(part):
        handles: list[int] = []
        try:
            win32gui.EnumWindows(lambda h, acc: acc.append(h) if win32gui.IsWindowVisible(h) else None, handles)
        except Exception:
            return orig_find(part)
        for h in handles:
            try:
                title = _safe_text(h) or ""
                if part not in title:
                    continue
                if "Edit Form" in part and callable(is_exc) and is_exc(h):
                    continue
                if part == "VAT Purchase Register" and _re.search(r"with details|detailed", title, _re.I):
                    continue
                return hwnd_wrapper(h)
            except Exception:
                continue
        return None

    erp_mod.find = find
    erp_mod._release_robust_find = True

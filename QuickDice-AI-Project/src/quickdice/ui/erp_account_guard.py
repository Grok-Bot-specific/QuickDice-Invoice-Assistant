"""ERP 账套核验：界面录票前确认 ERP 里打开的是不是配置里那家公司。

用户现场踩过：ERP 停在另一家账套时开始录入，票据会进错公司。
这里只读主窗口标题，不做任何点击。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

ERP_HINTS = ("QuickDice ERP",)
# 浏览器标签页、资源管理器打开的同名文件夹也带同样字样，必须排除，否则会当成桌面 ERP
BROWSERS = ("explorer", "chrome", "msedge", "firefox", "brave", "opera", "vivaldi", "iexplore", "safari")


@dataclass(frozen=True)
class AccountCheck:
    ok: bool
    erp_name: str          # ERP 标题里的公司名（读不到为空）
    config_name: str
    detail: str

    @property
    def label(self) -> str:
        if not self.erp_name:
            return "ERP 未连接"
        return f"账套：{self.erp_name}"


def _process_name(hwnd) -> str:
    try:
        import win32process, psutil
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        return psutil.Process(pid).name().lower()
    except Exception:
        return ""


def read_erp_title() -> str:
    """读 ERP 主窗口标题；没开/没登录返回空串。浏览器窗口不算。"""
    try:
        import win32gui
    except Exception:
        return ""
    found: list[str] = []

    def walk(hwnd, _):
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            title = win32gui.GetWindowText(hwnd) or ""
        except Exception:
            return True
        if not any(hint in title for hint in ERP_HINTS):
            return True
        name = _process_name(hwnd)
        if not name or any(browser in name for browser in BROWSERS):
            return True          # 网页版 ERP 不当作桌面账套
        found.append(title)
        return True

    try:
        win32gui.EnumWindows(walk, None)
    except Exception:
        return ""
    return found[0] if found else ""


def erp_company(title: str) -> str:
    """从 “Demo Sample Trading Co Arabia Contracting Company(DEMO) QuickDice ERP ...” 取公司名。"""
    if not title:
        return ""
    head = re.split(r"QuickDice ERP", title, maxsplit=1)[0]
    head = head.strip()
    head = re.sub(r"V-?\d+(\.\d+)*", "", head).strip(" -–—:[]")
    return head


def _norm(text: str) -> str:
    return re.sub(r"[^0-9a-z\u0600-\u06ff]+", "", (text or "").casefold())


def check(config_name: str, title: str | None = None) -> AccountCheck:
    """比对 ERP 账套名与配置公司名；任一方为空时判为不通过（宁可不放行）。"""
    title = read_erp_title() if title is None else title
    erp_name = erp_company(title)
    config_name = (config_name or "").strip()
    if not erp_name:
        return AccountCheck(False, "", config_name, "ERP 未运行或未登录")
    if not config_name:
        return AccountCheck(False, erp_name, "", "尚未选择公司")
    a, b = _norm(erp_name), _norm(config_name)
    if a == b:
        return AccountCheck(True, erp_name, config_name, "与配置一致")
    if a and b and (a in b or b in a):
        return AccountCheck(True, erp_name, config_name, "与配置一致（名称写法不同）")
    return AccountCheck(False, erp_name, config_name, f"ERP 当前是「{erp_name}」，配置是「{config_name}」")

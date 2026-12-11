"""启动器选择窗：三个大按钮（我要录票 / 我要检票 / 我要发布），键盘 1/2/3 也能选。

用标准库 tkinter，整个打包进 exe：选择窗不需要从项目所在的盘加载 Qt（2026-12-02 实测 E 盘慢时要 90 秒以上）。
"""

from __future__ import annotations

import sys
import threading
import tkinter as tk
from pathlib import Path

from . import core

NAME = "QuickDice ERP 自动化助手"
# 窗口标题里用不换行空格：看着一样，但录票、检票、发布按「QuickDice ERP」找 ERP 窗口时不会误认成它
TITLE = NAME.replace(" ", "\u00a0")
FONT = "Microsoft YaHei UI"
BG, CARD, LINE, BLUE, HOVER, INK, MUTED = "#f6f8fb", "#ffffff", "#d5dde8", "#3b82f6", "#f0f6ff", "#1f2d3d", "#6b7785"
# 每个按钮左边的色块：一个字 + 一种颜色，不依赖外部图片
BADGES = {"entry": ("录", "#3b82f6"), "inspect": ("检", "#0f9d7a"), "release": ("发", "#d97706")}


class Card(tk.Frame):
    """一个可点、可用键盘选中的大按钮。"""

    def __init__(self, parent: tk.Misc, index: int, app: core.AppSpec, px, command) -> None:
        super().__init__(parent, bg=CARD, highlightthickness=1, highlightbackground=LINE, highlightcolor=BLUE,
                         takefocus=1, cursor="hand2")
        self.title_text = f"{index}. {app.title}"
        self.command = command
        self.enabled = True
        word, color = BADGES[app.key]
        badge = tk.Label(self, text=word, bg=color, fg="white", font=(FONT, 14, "bold"), width=3, pady=px(8))
        badge.pack(side="left", padx=px(14), pady=px(12))
        body = tk.Frame(self, bg=CARD)
        body.pack(side="left", fill="both", expand=True, pady=px(10))
        self.title = tk.Label(body, text=self.title_text, bg=CARD, fg=INK, font=(FONT, 12, "bold"), anchor="w")
        self.title.pack(fill="x")
        hint = tk.Label(body, text=app.hint, bg=CARD, fg=MUTED, font=(FONT, 9), anchor="w")
        hint.pack(fill="x")
        self._plain = [self, body, self.title, hint]
        for w in (*self._plain, badge):
            w.bind("<Button-1>", lambda _e: self.invoke())
        self.bind("<Enter>", lambda _e: self._paint(HOVER))
        self.bind("<Leave>", lambda _e: self._paint(CARD))
        for key in ("<Return>", "<space>"):
            self.bind(key, lambda _e: self.invoke())

    def _paint(self, color: str) -> None:
        for w in self._plain:
            w.configure(bg=color if self.enabled else CARD)

    def set_enabled(self, on: bool) -> None:
        self.enabled = on
        self.title.configure(fg=INK if on else "#9aa5b1")

    def invoke(self) -> None:
        if self.enabled:
            self.command()


class ChooserWindow:
    def __init__(self, root: Path) -> None:
        self.root = root
        if sys.platform == "win32":
            import ctypes

            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(1)  # 高分屏不糊
            except (AttributeError, OSError):
                pass
        self.tk = tk.Tk()
        self.tk.withdraw()
        scale = self.tk.winfo_fpixels("1i") / 96.0
        self.px = px = lambda n: int(n * scale)
        self.tk.title(TITLE)
        self.tk.configure(bg=BG)
        self.tk.resizable(False, False)
        try:
            ico = sys.executable if getattr(sys, "frozen", False) else str(
                root / core.BASE_PROJECT / "assets" / "QuickDice_ERP_Solutions.ico")
            self.tk.iconbitmap(default=ico)
        except tk.TclError:
            pass  # 没有图标不影响使用
        box = tk.Frame(self.tk, bg=BG)
        box.pack(padx=px(28), pady=px(22))
        tk.Label(box, text=NAME, bg=BG, fg=INK, font=(FONT, 15, "bold"), anchor="w").pack(fill="x")
        tk.Label(box, text="请选择要做的事（也可以按键盘 1 / 2 / 3）。同一时间只能运行一个程序。",
                 bg=BG, fg=MUTED, font=(FONT, 9), anchor="w").pack(fill="x", pady=(px(4), px(10)))
        self.buttons: dict[str, Card] = {}
        for i, app in enumerate(core.APPS, start=1):
            card = Card(box, i, app, px, lambda a=app: self.choose(a))
            card.pack(fill="x", pady=px(5))
            self.buttons[app.key] = card
            self.tk.bind(str(i), lambda _e, c=card: c.invoke())
        self.status = tk.Label(box, text="", bg=BG, fg=MUTED, font=(FONT, 9), anchor="w", justify="left",
                               wraplength=px(420))
        self.status.pack(fill="x", pady=(px(8), 0))
        self.tk.update_idletasks()
        w, h = self.tk.winfo_reqwidth(), self.tk.winfo_reqheight()
        self.tk.geometry(f"+{(self.tk.winfo_screenwidth() - w) // 2}+{(self.tk.winfo_screenheight() - h) // 3}")

    def run(self) -> int:
        self.tk.deiconify()
        self.tk.lift()
        self.tk.focus_force()
        if getattr(sys, "frozen", False):
            self.tk.after(300, self._shortcut)
        self.tk.after(500, self.ensure_runtime)
        self.tk.mainloop()
        return 0

    # ------------------------------------------------------------------ 运行环境
    def has_runtime(self) -> bool:
        return core.venv_python(self.root).exists()

    def ensure_runtime(self) -> bool:
        """没有运行环境时问一次要不要下载；已经有了返回 True。"""
        if self.has_runtime():
            return True
        from . import runtime_setup

        try:
            m = runtime_setup.load_manifest(self.root)
        except runtime_setup.RuntimeSetupError as exc:
            self._dialog("缺少运行环境", str(exc), ["知道了"])
            return False
        size_mb = m.size / 1024 / 1024
        text = (f"第一次使用，需要先下载运行环境（约 {size_mb:.0f} MB，只下载一次）。\n"
                f"下载后放在本文件夹的 runtime 里，不用另外安装 Python。\n\n"
                f"网速慢时可能要十几分钟；中途断了，下次打开会接着下。")
        if self._dialog("下载运行环境", text, ["现在下载", "以后再说"]) != "现在下载":
            self.status.configure(text="还没有运行环境，三个程序暂时打不开。需要时再打开本程序下载。")
            return False
        self._install_runtime()
        return False

    def _install_runtime(self) -> None:
        from tkinter import ttk

        from . import runtime_setup

        px = self.px
        self._set_busy(True, "正在准备运行环境…")
        top = tk.Toplevel(self.tk, bg=BG)
        top.title("下载运行环境")
        top.resizable(False, False)
        top.transient(self.tk)
        label = tk.Label(top, text="正在连接…", bg=BG, fg=INK, font=(FONT, 10), anchor="w", width=46)
        label.pack(padx=px(24), pady=(px(20), px(8)), fill="x")
        bar = ttk.Progressbar(top, length=px(420), mode="determinate", maximum=1000)
        bar.pack(padx=px(24), pady=(0, px(12)))
        cancel = threading.Event()
        tk.Button(top, text="取消", font=(FONT, 10), padx=px(12), command=cancel.set).pack(
            anchor="e", padx=px(20), pady=(0, px(16)))
        top.protocol("WM_DELETE_WINDOW", cancel.set)
        top.update_idletasks()
        top.geometry(f"+{self.tk.winfo_rootx() + px(20)}+{self.tk.winfo_rooty() + px(60)}")
        state = {"phase": "download", "done": 0, "total": 1, "result": None}
        names = {"download": "下载", "verify": "校验", "extract": "解压"}

        def progress(phase: str, done: int, total: int) -> None:
            state.update(phase=phase, done=done, total=max(total, 1))

        def work() -> None:
            try:
                runtime_setup.install(self.root, progress, cancel)
                state["result"] = ""
            except runtime_setup.RuntimeSetupError as exc:
                state["result"] = str(exc)
            except Exception as exc:  # noqa: BLE001 - 任何错误都要告诉用户
                state["result"] = f"{type(exc).__name__}: {exc}"

        def poll() -> None:
            done, total = state["done"], state["total"]
            if state["phase"] == "download":
                label.configure(text=f"正在下载：{done / 1048576:.0f} / {total / 1048576:.0f} MB")
            else:
                label.configure(text=f"正在{names.get(state['phase'], '')}：{done * 100 // total}%")
            bar["value"] = done * 1000 // total
            if state["result"] is None:
                self.tk.after(300, poll)
                return
            top.destroy()
            self._set_busy(False)
            if state["result"] == "" and self.has_runtime():
                self.status.configure(text="运行环境已装好，可以选择要做的事了。")
            else:
                self.status.configure(text="运行环境没有装好。")
                self._dialog("运行环境没有装好", str(state["result"] or "未知原因"), ["知道了"])

        threading.Thread(target=work, daemon=True).start()
        poll()

    def _shortcut(self) -> None:
        if core.ensure_desktop_shortcut(Path(sys.executable).resolve()) and not self.status.cget("text"):
            self.status.configure(text="已在桌面放了快捷方式，以后从桌面双击就能打开。")

    def close(self) -> None:
        self.tk.destroy()

    # ------------------------------------------------------------------ 动作
    def _set_busy(self, busy: bool, text: str = "") -> None:
        for card in self.buttons.values():
            card.set_enabled(not busy)
        self.status.configure(text=text)
        self.tk.update_idletasks()

    def choose(self, app: core.AppSpec) -> None:
        if not self.ensure_runtime():
            return
        self._set_busy(True, f"正在打开{app.name}程序，请稍候…")
        running = core.find_running()
        if running is not None:
            self._set_busy(False)
            self._ask_switch(app, *running)
            return
        done: list[core.LaunchResult] = []

        def work() -> None:
            try:
                done.append(core.launch(self.root, app, window_seconds=core.WINDOW_WAIT_SECONDS))
            except Exception as exc:  # noqa: BLE001 - 任何启动错误都要告诉用户，不能一直停在「正在打开」
                done.append(core.LaunchResult(False, message=f"{type(exc).__name__}: {exc}"))

        threading.Thread(target=work, daemon=True).start()
        self._wait(app, done)

    def _wait(self, app: core.AppSpec, done: list) -> None:
        if not done:
            self.tk.after(200, self._wait, app, done)
        elif done[0].ok:
            self.close()
        else:
            self._set_busy(False)
            self._dialog(f"{app.name}程序没有打开", done[0].message, ["知道了"])

    def _ask_switch(self, wanted: core.AppSpec, running: core.AppSpec, pid: int) -> None:
        if wanted.key == running.key:
            text = f"{running.name}程序已经在运行。"
        else:
            text = (f"{running.name}程序正在运行。\n三个程序都操作同一个 ERP，不能同时运行。\n"
                    f"请先关闭{running.name}程序，再打开{wanted.name}程序。")
        if self._dialog(f"{running.name}正在运行", text, ["切换到它", "取消"]) != "切换到它":
            return
        if core.bring_to_front(pid):
            self.close()
        else:
            self._dialog("没能切换", f"没找到{running.name}程序的窗口（进程号 {pid}），它可能还在启动中。", ["知道了"])

    def _dialog(self, title: str, text: str, buttons: list[str]) -> str:
        """中文按钮的提示框，返回点了哪个；直接关掉返回空串。"""
        picked = [""]
        px = self.px
        top = tk.Toplevel(self.tk, bg=BG)
        top.title(title)
        top.resizable(False, False)
        top.transient(self.tk)
        tk.Label(top, text=text, bg=BG, fg=INK, font=(FONT, 10), justify="left", anchor="w",
                 wraplength=px(440)).pack(padx=px(24), pady=(px(20), px(12)), fill="x")
        row = tk.Frame(top, bg=BG)
        row.pack(anchor="e", padx=px(20), pady=(0, px(16)))

        def pick(name: str) -> None:
            picked[0] = name
            top.destroy()

        for i, name in enumerate(buttons):
            b = tk.Button(row, text=name, font=(FONT, 10), padx=px(12), command=lambda n=name: pick(n))
            b.pack(side="left", padx=px(4))
            b.bind("<Return>", lambda _e, n=name: pick(n))
            if i == 0:
                b.focus_set()
        top.bind("<Escape>", lambda _e: top.destroy())
        top.update_idletasks()
        top.geometry(f"+{self.tk.winfo_rootx() + px(20)}+{self.tk.winfo_rooty() + px(60)}")
        top.grab_set()
        self.tk.wait_window(top)
        return picked[0]


def show_existing() -> bool:
    """选择窗已经开着（连续双击了两次）：切到那个窗口，不再开第二个。"""
    if sys.platform != "win32":
        return False
    import ctypes

    hwnd = ctypes.windll.user32.FindWindowW("TkTopLevel", TITLE)
    if hwnd:
        ctypes.windll.user32.SetForegroundWindow(hwnd)
    return bool(hwnd)

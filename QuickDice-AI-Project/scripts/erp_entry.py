"Linear QuickDice VAT purchase entry: one invoice, steps in order, logged."
from __future__ import annotations

import argparse
import ctypes
import datetime as dt
import json
import os
from pathlib import Path
import re
import sys
import time

ctypes.windll.shcore.SetProcessDpiAwareness(2)
sys.path.insert(0, "src")
sys.path.insert(0, "scripts")
# 绝对路径兜底：不在项目根目录启动时，相对的 "src" 找不到 quickdice
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from quickdice.paths import DATA_DIR, OUTPUT_DIR, current_company_vat  # noqa: E402
from pywinauto import Desktop
from pywinauto.controls.hwndwrapper import HwndWrapper
import win32clipboard
import win32gui
import keys

LOG = Path("docs/phase3/ENTRY-LOG.md")
DATA = Path(os.environ.get("QUICKDICE_ENTRY_DATA") or OUTPUT_DIR / "ERP-ENTRY-DATA.json")
user32 = ctypes.windll.user32

# 弹窗采集开关：默认开启，写数据目录的 dialogs.jsonl。
# 关闭方式：set QUICKDICE_DIALOG_CAPTURE=off
_CAP_CFG = (os.environ.get("QUICKDICE_DIALOG_CAPTURE") or "").strip().lower()
CAPTURE_ON = _CAP_CFG not in ("off", "0", "false", "no")
CAPTURE = (Path(os.environ.get("QUICKDICE_DIALOG_CAPTURE") or DATA_DIR / "dialogs.jsonl")
           if CAPTURE_ON else None)
_SEEN = set()
_VERSION = {"value": "", "probed": False}
_SKIP_TITLE = ("QuickDice ERP", "VAT Purchase Edit Form", "VAT Purchase Register",
               "Inventory List", "Document Viewer", "VAT Purchase Details")
_ERP = {"pids": set(), "at": 0.0}

# 全流程时间线：记录每一步、每次窗口等待、每票起止，用于和既有耗时数据互相验证。
# 关闭方式：set QUICKDICE_TIMELINE=off
_TL_CFG = (os.environ.get("QUICKDICE_TIMELINE") or "").strip().lower()
TIMELINE_ON = _TL_CFG not in ("off", "0", "false", "no")
TIMELINE = (Path(os.environ.get("QUICKDICE_TIMELINE") or DATA_DIR / "timeline.jsonl")
            if TIMELINE_ON else None)
_T0 = {"at": None, "ticket": ""}
_FORM = {"value": "", "at": 0.0}


_LAST = {"at": None}
VOUCHER_RE = re.compile(r"PUR-\d{4}-\d+")


class HumanTakeover(RuntimeError):
    """用户接管后页面状态无法继续：交给批处理暂停，不在坏页面上继续点。"""


class HumanGuard:
    """鼠标异动 = 用户接管 → 暂停；静止 10 秒 → 先看页面，再决定继续。

    客户端用户可能碰一下鼠标、顺手把窗口关了。没有这个机制，自动化会在
    被破坏的界面上继续点，把已经填好的单据做废（2026-11-20 用户要求）。
    """

    IDLE_SECONDS = 3.0           # 真人停手 3 秒就继续（原来是 10 秒，用户嫌等太久）
    QUIET_BEFORE_PAUSE = 1.5     # 最近 1.5 秒内有「真人」鼠标输入 = 用户接管

    _hook_installed = False
    _human_at = 0.0              # 最近一次真实鼠标事件的时间戳
    _callback = None             # 必须保引用，否则回调被 GC 后直接崩进程

    def __init__(self):
        self._install_hook()

    @classmethod
    def _install_hook(cls) -> None:
        """装 WH_MOUSE_LL 钩子，只认真实输入（过滤 LLMHF_INJECTED）。

        为什么不再「比较鼠标位置」：自动化自己的点击也会挪鼠标，paste() 时又把
        当前位置记成基准，用户移动当场被洗白，永远检测不到（2026-11-21 用户实测：
        动鼠标照常录票，日志里一次 pause 都没有）。低级钩子能区分「人操作的」和
        「SendInput 注入的」，才靠得住。
        """
        if cls._hook_installed:
            return
        cls._hook_installed = True
        try:
            import ctypes
            import threading
            from ctypes import wintypes

            user32 = ctypes.windll.user32

            class MSLLHOOKSTRUCT(ctypes.Structure):
                _fields_ = [("pt", wintypes.POINT), ("mouseData", wintypes.DWORD),
                            ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                            ("dwExtraInfo", ctypes.c_void_p)]

            HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int,
                                          wintypes.WPARAM, wintypes.LPARAM)

            # 不声明 argtypes 的话，64 位下 LPARAM 会被当成 int 传，
            # 回调里直接 OverflowError、钩子链断掉（2026-11-21 实测）。
            user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                              wintypes.WPARAM, wintypes.LPARAM]
            user32.CallNextHookEx.restype = ctypes.c_ssize_t
            user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC,
                                                 ctypes.c_void_p, wintypes.DWORD]
            user32.SetWindowsHookExW.restype = ctypes.c_void_p

            def proc(n_code, w_param, l_param):
                if n_code >= 0:
                    try:
                        info = ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                        if not (info.flags & 0x00000001):    # LLMHF_INJECTED
                            cls._human_at = time.time()
                    except Exception:
                        pass
                return user32.CallNextHookEx(None, n_code, w_param, l_param)

            callback = HOOKPROC(proc)
            cls._callback = callback

            def pump():
                # 钩子必须装在带消息循环的线程里，否则收不到回调
                hook = user32.SetWindowsHookExW(14, callback, None, 0)   # WH_MOUSE_LL
                if not hook:
                    print("[warn] 鼠标钩子安装失败：SetWindowsHookEx 返回 0", flush=True)
                    return
                msg = wintypes.MSG()
                while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))

            threading.Thread(target=pump, name="mouse-guard", daemon=True).start()
            time.sleep(0.4)
        except Exception as exc:
            print(f"[warn] 鼠标钩子不可用：{type(exc).__name__}: {exc}", flush=True)

    def mark(self):
        """保留空实现：钩子方案不再依赖位置比较。"""
        return

    def _wait_pause(self, stage=""):
        """用户点了暂停：停在检查点等，直到点「继续」把开关删掉。"""
        try:
            if not PAUSE_FLAG.is_file():
                return
        except OSError:
            return
        log(f"[pause] 用户暂停，流程停下（{stage}）")
        while True:
            time.sleep(0.5)
            try:
                if not PAUSE_FLAG.is_file():
                    break
            except OSError:
                break
        log(f"[resume] 用户继续（{stage}）")

    def check(self, stage=""):
        """动作之间调用：先看暂停开关，再看有没有真人动过鼠标。"""
        self._wait_pause(stage)
        if not self._human_at:
            return True
        quiet = time.time() - self._human_at
        if quiet >= self.QUIET_BEFORE_PAUSE:
            return True
        log(f"[pause] 检测到人工操作鼠标（{quiet:.1f}s 前），判定为接管（{stage}）")
        return self._wait_human_idle(stage)

    def _wait_human_idle(self, stage):
        """等真人停手：连续 IDLE_SECONDS 秒没有新的真实鼠标输入。"""
        last = self._human_at
        while True:
            time.sleep(0.4)
            if self._human_at != last:
                last = self._human_at
                continue
            if time.time() - last >= self.IDLE_SECONDS:
                break
        log(f"[resume] 鼠标已静止 {self.IDLE_SECONDS:.0f} 秒，检查页面状态")
        return self._analyze(stage)

    def _analyze(self, stage):
        """恢复前只判断「现在页面停在哪一步、下一步该做什么」，不读明细。

        用户 2026-11-21 要求：暂停恢复时别去读明细（一次能卡 60 秒），
        只要确认当前页面处于哪个阶段，从下一步继续就行。
        """
        # 2026-11-22 用户规则（R-54）：接管后**不从头重做**——读出停在哪一步、复核页面适合下一步，
        # 从下一步直接继续（中途重做会再产生一张空票）。页面暂时认不出时原地等它恢复，不抛错、不跳票。
        # 实测：第 2 张失败后 ERP 连弹「Error on Retrieving VAT Purchase Register」，恢复时两种窗口都没找到，
        # 原来直接抛 HumanTakeover，2026/33077 被当失败跳过。
        waited = 0.0
        while True:
            handle_dialogs(f"接管恢复（{stage}）")
            form = find("VAT Purchase Edit Form")
            if form is not None:
                break
            if find("VAT Purchase Register") is not None or erp_form(fresh=True) == "VAT Purchase Register":
                # 还没打开表单、或已经保存关闭，都停在 Register——这是正常状态。
                log(f"[resume] 当前在 Register 页（表单未打开），从下一步继续（{stage}）")
                return True
            if waited == 0 or int(waited) % 30 == 0:
                log(f"[resume] 暂时认不出 ERP 页面，原地等待恢复，不重做本票（{stage}，已等 {waited:.0f}s）")
            self._wait_pause(stage)
            time.sleep(2.0)
            waited += 2.0
        activate(form, maximize=True)
        time.sleep(0.3)

        # 恢复不能只看「停在哪个页签」：附件可能还在上传就退出了，
        # 盲目从下一步继续会直接跳去 Save Document，附件根本没进去（2026-11-21 实测）。
        # 按页面上的实际残留物判断停在哪儿：
        if find("Document Viewer") is not None:
            log(f"[resume] 检测到 Document Viewer 仍打开 → 停在第 19~21 步（附件），重做附件（{stage}）")
            return "attachment"
        # 明细是否已经上传：能读到行就说明第 16 步过了
        if _other_details_active(form):
            where = "Other Details 页（第 8~21 步之间）"
        else:
            where = "表头页（第 3~7 步之间）"
        log(f"[resume] 页面停在{where}，从下一步继续（{stage}）")
        return True


_GUARD = HumanGuard()

# 用户暂停开关：GUI 的「暂停」按钮写这个文件，录入在检查点停下等它消失。
PAUSE_FLAG = DATA_DIR / "erp-pause.flag"
# R-106：要强制新建供应商的票号清单（JSON 数组）。放在录入数据之外，重新生成录入数据也不会丢；新建成功后自动删掉该票号
FORCE_NEW_SUPPLIER_FILE = DATA_DIR / "force-new-supplier.json"


def force_new_supplier_keys() -> set:
    try:
        return {str(k) for k in json.loads(FORCE_NEW_SUPPLIER_FILE.read_text("utf-8"))}
    except Exception:
        return set()


def drop_force_new_supplier(key) -> None:
    keys = force_new_supplier_keys()
    if str(key) not in keys:
        return
    keys.discard(str(key))
    try:
        from quickdice.paths import atomic_write_text      # R-36：覆盖已有文件走原子写
        atomic_write_text(FORCE_NEW_SUPPLIER_FILE, json.dumps(sorted(keys), ensure_ascii=False))
    except OSError as exc:
        log(f"[warn] 强制新建清单没能删掉 {key}：{exc}")


def log(line):
    now = dt.datetime.now()
    delta = (now - _LAST["at"]).total_seconds() if _LAST["at"] else 0.0
    _LAST["at"] = now
    text = f"- {now:%H:%M:%S} [+{delta:5.1f}s] {line}"
    print(text, flush=True)
    # 日志写盘失败（exFAT 句柄延迟/杀软扫描锁）不得中断录入流程。
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as handle:
            handle.write(text + "\n")
    except OSError:
        pass
    # 同一条步骤同时进时间线：既有可读日志，也有可统计的结构化记录。
    stamp("step", text=line, since_last=round(delta, 2))


def windows():
    """枚举可见顶层窗口。

    实测（2026-11-19）：pywinauto 的 Desktop().windows() 在这台机器上返回 462 个窗口
    （含隐藏窗口和子窗口），而真正可见的顶层窗口只有 23 个。遍历那 462 个时，
    每个都要跨进程读 class / pid / 标题，ERP 又跑在 Radmin 上，单次几十毫秒，
    一次 drain_dialogs 就能花十几秒。改用 EnumWindows 只拿可见顶层窗口，
    属性查询也走本地 API，快一个数量级。
    """
    handles = []

    def _collect(hwnd, _):
        try:
            if win32gui.IsWindowVisible(hwnd):
                handles.append(hwnd)
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(_collect, None)
    except Exception:
        return
    for hwnd in handles:
        try:
            # R-105 已回退（2026-12-06 实测）：不许改成不发消息的 GetWindowText。window_text() 给忙碌的 ERP 发 WM_GETTEXT
            # 会等它处理完——这正是全链路的隐性节奏：很多等待按「轮询次数」写，查得太快就提前超时、打字比 ERP 快
            yield HwndWrapper(hwnd)
        except Exception:
            continue


def find(part):
    for w in windows():
        try:
            if part in w.window_text():
                # 「未经处理的异常」框和表单同名（VAT Purchase Edit Form），找表单时必须排除它（2026-11-24 实测：
                # 拿到异常框当表单，点完「继续」它消失，切前台失败，补救点击落到屏幕左上角弹出系统菜单）
                if "Edit Form" in part and _is_exception_dialog(w.handle):
                    continue
                # 「VAT Purchase Register with Details」（Detailed Register）不是列表页：2026-11-24 实测被误认成
                # Register 页，在上面点 Add New 毫无反应，连续 5 张「edit form did not open」
                if part == "VAT Purchase Register" and re.search(r"with details|detailed", w.window_text(), re.I):
                    continue
                return w
        except Exception:
            continue
    return None


def _close_system_menu():
    """窗口系统菜单（还原/移动/大小/最小化/最大化/关闭，类名 #32768）开着时切不到前台：只对菜单发 Esc 关掉。"""
    try:
        import win32gui
        menus = []
        win32gui.EnumWindows(lambda h, acc: acc.append(h) if win32gui.IsWindowVisible(h)
                             and win32gui.GetClassName(h) == "#32768" else None, menus)
        for h in menus:
            win32gui.PostMessage(h, 0x0100, 0x1B, 0)       # WM_KEYDOWN Esc
            win32gui.PostMessage(h, 0x0101, 0x1B, 0)
        if menus:
            log(f"[warn] 发现 {len(menus)} 个打开着的系统菜单，已关掉")
            time.sleep(0.4)
        return bool(menus)
    except Exception:
        return False


def wait_for(part, seconds=30.0):
    start = time.time()
    deadline = start + seconds
    while time.time() < deadline:
        win = find(part)
        if win is not None:
            cost = time.time() - start
            if cost >= 1.0:
                log(f"[perf] 窗口「{part}」就绪 {cost:.2f}s")
            stamp("window_wait", target=part, seconds=round(cost, 2), limit=seconds, ok=True)
            return win
        time.sleep(0.4)
    log(f"[perf] 窗口「{part}」超时 {seconds:.0f}s")
    # 卡顿先排网络：本地网络没问题再看 Radmin 隧道是不是断连（2026-11-19 规则）
    ensure_network(f"等待「{part}」超时")
    stamp("window_wait", target=part, seconds=round(time.time() - start, 2), limit=seconds, ok=False)
    return None


def activate(win, maximize=False):
    """切前台；失败直接报错——否则后续坐标点击会落到别的程序上，表现得像"ERP 没反应"。

    Windows 前台锁会拒绝后台进程的 SetForegroundWindow；实测「真实点击标题栏」
    能解除锁（鼠标输入事件让本进程获得前台权限）。这是批处理从 GUI 里拉起时
    唯一可靠的方式。
    """
    if not user32.IsWindow(win.handle):
        # 窗口已经没了（例如拿到的是已关掉的异常框）：绝不去点「标题栏」——坐标会是 0，点到屏幕左上角弹系统菜单
        raise RuntimeError("要切前台的窗口已经不存在（可能是已关闭的弹窗）")
    _close_system_menu()
    if keys.activate(win.handle, maximize=maximize):
        return
    # 2026-11-22 实测：录票中有人点了本应用的「暂停」（或别的窗口一时占了前台），000097 刚打开表单就
    # 因切不到前台整张失败、白耗一个凭证号。现在先过暂停检查点（点了暂停就等继续），再重试 3 次。
    for attempt in range(3):
        _GUARD._wait_pause("切前台")
        _close_system_menu()
        try:
            rect = win.rectangle()
            # 只在窗口尺寸正常时点标题栏中间；不点左侧 60 像素（那里是窗口图标，点了弹系统菜单）
            if rect.width() > 300 and rect.height() > 100:
                x = max((rect.left + rect.right) // 2, rect.left + 60)
                keys.click(x, max(rect.top + 10, 2), 0.8)
        except Exception:
            pass
        if keys.activate(win.handle, maximize=maximize):
            if attempt:
                log(f"[retry] 第 {attempt + 1} 次切前台成功")
            return
        time.sleep(1.5)
    raise RuntimeError(f"窗口未切到前台：{(win.window_text() or '')[:40]}（当前前台被其他窗口占用）")


def click(x, y, wait=0.8):
    # 每次点击前都过一遍人工检测：只靠 7 个大步骤检查太稀，用户动完鼠标
    # 自动化往往已经又走了好几个动作（2026-11-21 用户实测）。
    _GUARD.check("点击")
    keys.click(x, y, wait)
    _GUARD.mark()


_BIG_WINDOWS = ("QuickDice ERP", "Inventory List", "Document Viewer", "Ledger Account")


def _root_at(x, y):
    """坐标处的顶层窗口句柄。"""
    try:
        import win32gui
        return win32gui.GetAncestor(win32gui.WindowFromPoint((int(x), int(y))), 2)   # GA_ROOT
    except Exception:
        return 0


def _is_dialog_window(hwnd):
    """是不是弹窗：标准 #32770，或带「继续 / 退出」的异常框（标题和表单同名，不能只看标题）。"""
    if not hwnd:
        return False
    try:
        import win32gui
        if win32gui.GetClassName(hwnd) == "#32770":
            return True
        return _is_exception_dialog(hwnd)
    except Exception:
        return False


def _is_exception_dialog(hwnd):
    try:
        import win32gui
        kids = []
        win32gui.EnumChildWindows(hwnd, lambda c, acc: acc.append(c), kids)
        if len(kids) > 40:          # 表单有几百个子控件，异常框只有十几个：不去逐个读文字（ERP 忙时会卡）
            return False
        labels = [(win32gui.GetWindowText(c) or "").strip().lower() for c in kids]
        return (any(t.startswith(("继续", "continue")) for t in labels)
                and any(t.startswith(("退出", "quit")) for t in labels))
    except Exception:
        return False


def double_click(x, y, wait=0.8):
    """弹窗绝不能双击（用户 2026-11-24）：双击会把弹窗放大到占满全屏，之后所有坐标定位都错。
    双击前看坐标处是不是弹窗：是就先清弹窗，再改成单击。"""
    _GUARD.check("双击")
    if _is_dialog_window(_root_at(x, y)):
        log("[warn] 要双击的位置上是弹窗：不双击（会放大到全屏），先清弹窗再单击")
        clear_blockers("双击前")
        keys.click(x, y, wait)
    else:
        keys.double_click(x, y, wait)
    _GUARD.mark()


def restore_minimized(part):
    """ERP 窗口（标题含 part）自己缩到了任务栏 → 还原并最大化。返回是否做了还原。

    2026-11-24 用户实测：Document Viewer 点完 Save Document 后有时会自动最小化；
    被最小化的窗口连同它拥有的「File Attached and Saved Successfully」弹窗一起隐藏，
    windows() 只枚举可见窗口 → 成功弹窗永远抓不到、Close 也看不到变黄，后面全卡住。
    最小化窗口不可见，用 find() 找不到，这里直接枚举全部顶层窗口按标题找。"""
    found = []

    def _collect(hwnd, _):
        try:
            if part in (win32gui.GetWindowText(hwnd) or "") and user32.IsIconic(hwnd):
                found.append(hwnd)
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(_collect, None)
    except Exception:
        return False
    for hwnd in found:
        try:
            user32.ShowWindow(hwnd, 9)        # SW_RESTORE：连带把它拥有的弹窗一起显示出来
            time.sleep(0.3)
            user32.ShowWindow(hwnd, 3)        # SW_MAXIMIZE：按最大化坐标点 Close / 看变黄
            log(f"[warn] 「{part}」被自动最小化，已还原并最大化")
        except Exception:
            continue
    if found:
        time.sleep(0.8)
    return bool(found)


def restore_maximized_dialogs():
    """弹窗被放大到全屏（误双击了标题栏）→ 还原，否则后面按坐标点击全部落空。"""
    try:
        for w in windows():
            h = w.handle
            if user32.IsZoomed(h) and _is_dialog_window(h):
                user32.ShowWindow(h, 9)       # SW_RESTORE
                log(f"[warn] 弹窗「{(w.window_text() or '')[:30]}」被放大到全屏，已还原")
    except Exception:
        pass


def edits(win):
    out = []
    for child in win.descendants():
        try:
            if "EDIT" not in child.class_name().upper():
                continue
            txt = child.window_text()
            r = child.rectangle()
        except Exception:
            continue
        if r.width() < 20:
            continue
        out.append((r, txt))
    return out


def read_near(win, x, y):
    # 快速路径：直接读命中点的窗口文本。原实现每次遍历整棵控件树（28 EDIT + 88 Window），单次 2–4s，
    # 是单票 208s 里最大的隐性开销。
    try:
        h = win32gui.WindowFromPoint((int(x), int(y)))
        for _ in range(4):
            if not h:
                break
            if "EDIT" in win32gui.GetClassName(h).upper():
                text = win32gui.GetWindowText(h)
                if text.strip():
                    return text
                break
            h = win32gui.GetParent(h)
    except Exception:
        pass
    hit = []
    for r, txt in edits(win):
        if r.left <= x <= r.right and r.top <= y <= r.bottom and txt.strip():
            hit.append(txt)
    if hit:
        return hit[-1]
    best = None
    for r, txt in edits(win):
        cx = (r.left + r.right) // 2
        cy = (r.top + r.bottom) // 2
        dist = abs(cx - x) + abs(cy - y)
        if best is None or dist < best[0]:
            best = (dist, txt)
    return best[1] if best else ""


# ---- 弹窗采集：观察与处置严格分离，且只看 ERP 自己的窗口 ------------------
# 目的：积累真实弹窗样本，供后续归类建规则库。
#   · 进程过滤：只处理 ERP.exe 的窗口。浏览器/聊天软件的窗口和弹窗一概不看、
#     不点——否则 drain_dialogs 会点掉别人的对话框并抢走前台焦点。
#   · #32770 沿用原有处置逻辑，采集只是点掉之前旁路留证；
#   · 非 #32770（DevExpress 自绘，如 "Close the application?"）只记录窗口级
#     信息，绝不遍历子控件——下拉展开时任何额外枚举都会关闭下拉（CLAUDE.md §3.2）。
# 采集失败一律吞掉，绝不影响录票。

def erp_pids():
    """ERP.exe 的进程号集合；30 秒刷新一次，进程重启后自动跟上。"""
    now = time.time()
    if now - _ERP["at"] < 30:
        return _ERP["pids"]
    found = set()
    for w in windows():
        try:
            if "QuickDice ERP" in (w.window_text() or "") and w.class_name() != "CabinetWClass":  # 不是同名文件夹
                found.add(w.process_id())
        except Exception:
            continue
    _ERP["pids"] = found
    _ERP["at"] = now
    return found


def erp_form(fresh=False):
    """标题尾部 [VAT Purchase Register] 就是当前窗体名，比步号更适合做上下文。

    1 秒缓存：log() 一票要调用上百次，每次都枚举窗口没必要；窗体切换本身
    必然伴随 wait_for 或 sleep，超过 1 秒会自然刷新。
    """
    now = time.time()
    if not fresh and now - _FORM["at"] < 1.0:
        return _FORM["value"]
    _FORM["at"] = now
    for w in windows():
        try:
            title = w.window_text() or ""
        except Exception:
            continue
        if "QuickDice ERP" in title and "[" in title and "]" in title:
            _FORM["value"] = title[title.rindex("[") + 1:title.rindex("]")]
            return _FORM["value"]
    return _FORM["value"]


def stamp(kind, **fields):
    """写一条时间线事件。观测失败绝不能影响录票，异常全吞。"""
    if not TIMELINE_ON:
        return
    try:
        now = dt.datetime.now()
        start = _T0["at"]
        record = {
            "at": now.isoformat(timespec="milliseconds"),
            "kind": kind,
            "ticket": _T0["ticket"],
            "form": erp_form(),
            "since_start": round((now - start).total_seconds(), 2) if start else None,
        }
        record.update(fields)
        TIMELINE.parent.mkdir(parents=True, exist_ok=True)
        with TIMELINE.open("a", encoding="utf-8") as file:
            file.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception:
        pass


def erp_version():
    """从主窗口标题取 V-5.0.0.3934 形式的版本号，整个进程只探测一次。"""
    if _VERSION["probed"]:
        return _VERSION["value"]
    _VERSION["probed"] = True
    for w in windows():
        try:
            match = re.search(r"V-?\d+\.\d+\.\d+\.\d+", w.window_text() or "")
        except Exception:
            continue
        if match:
            _VERSION["value"] = match.group(0)
            break
    return _VERSION["value"]


def capture(step, win, texts=None, buttons=None, form=""):
    """落盘一条弹窗记录；同一窗口句柄只记一次，避免轮询重复。"""
    if not CAPTURE_ON:
        return
    try:
        handle = win.handle
        if handle in _SEEN:
            return
        _SEEN.add(handle)
        rect = win.rectangle()
        record = {
            "at": dt.datetime.now().isoformat(timespec="seconds"),
            "step": step,
            "form": form,
            "class": win.class_name(),
            "title": (win.window_text() or "")[:300],
            "texts": [str(t)[:400] for t in (texts or [])],
            "buttons": [str(b)[:60] for b in (buttons or [])],
            "rect": [rect.left, rect.top, rect.width(), rect.height()],
            "version": erp_version(),
        }
        CAPTURE.parent.mkdir(parents=True, exist_ok=True)
        with CAPTURE.open("a", encoding="utf-8") as file:
            file.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception:
        pass


def looks_like_dialog(win):
    """非 #32770 的粗筛：有标题、尺寸不超过屏幕 72%、不在主窗口名单。

    刻意只读窗口级属性，不碰子控件；宁可漏抓也不制造干扰。
    """
    try:
        title = (win.window_text() or "").strip()
        if not title or any(key in title for key in _SKIP_TITLE):
            return False
        rect = win.rectangle()
        if rect.width() < 80 or rect.height() < 40:
            return False
        if rect.width() > user32.GetSystemMetrics(0) * 0.72:
            return False
        if rect.height() > user32.GetSystemMetrics(1) * 0.72:
            return False
        return True
    except Exception:
        return False


# 实测弹窗处置策略
# 数据来源：data/timeline-manual.jsonl（两段真实录票，734 条 / 41 个弹窗 / 399 次点击）
#   2026-11-18 19:46–20:03（4 票）· 2026-11-19 13:52–14:03（3 票）
# 已剔除 5 段杂音会话（启动即关、程序自测），避免把无效样本带进策略。
DIALOG_SKIP = ("pdf document to attach",)      # 文件选择框：交给附件流程，绝不能点取消
# .NET 未处理异常框：实测出现在点 Add New 之后，说明表单加载失败——
# 页面数据不全、所有下拉都是空的，填什么都是错的。处置是关闭本单再重开一张。
DIALOG_NO_TOUCH = (".net framework",)
FORM_RELOAD = False       # drain_dialogs 置位，开单流程据此丢弃当前单据重开
OPEN_EXISTING_FORM = None  # R-126：补空白凭证模式下由 batch_entry 设成「打开指定空白凭证」的函数；平时为 None，照常点 Add New
DIALOG_WARN = ("retrieving vat purchase register",)  # 列表页检索失败：可忽略但要留痕
# 空标题的 ERP 内部异常（DBNull 转换失败）：实测每次新建单据都弹，点确定后流程照常。
# 但它意味着某个字段取不到值，保存后必须核对金额，不能当成功直接放过。
DIALOG_SOFT_ERROR = ("conversion from type", "dbnull")


STAGE = {"uploaded": False}


class FormBroken(RuntimeError):
    """表单加载失败（弹过「未经处理的异常」框）：下拉全空、不能用，必须放弃重开。批处理据此重试本票一次。"""


def dismiss_exception_dialogs(step=""):
    """ERP 的「应用程序中发生了未经处理的异常」框（用户 2026-11-24 说明）。

    它是 ERP 自己画的窗口（不是 #32770），标题和表单同名「VAT Purchase Edit Form」，原来认不出：
    清场把它当表单去点 Back，连试 3 次都失败，后面每张票都卡在清场。
    出现它 = 系统崩溃、这张表单没加载好（供应商、科目、成本中心下拉全空），必须关掉重开。
    只能点「继续」，**绝不能点「退出」——会把整个 ERP 关掉**。
    认法：同一个窗口里同时有「继续 / Continue」和「退出 / Quit」两个按钮。返回点掉的个数。
    """
    global FORM_RELOAD
    try:
        import win32gui
    except Exception:
        return 0
    pids = erp_pids()
    hit = 0
    for w in windows():
        try:
            if pids and w.process_id() not in pids:
                continue
            title = w.window_text() or ""
            if any(k in title for k in _BIG_WINDOWS):
                continue
            # 不按大小筛：异常框被误双击放大到全屏时也要认得出（按钮特征）
            buttons = []
            win32gui.EnumChildWindows(w.handle, lambda c, acc: acc.append(c), buttons)
            if len(buttons) > 40:            # 表单（几百个子控件）不是异常框，不逐个读文字
                continue
            labels = {c: (win32gui.GetWindowText(c) or "").strip() for c in buttons}
            cont = [c for c, t in labels.items() if t.lower().startswith(("继续", "continue"))]
            quit_ = [c for c, t in labels.items() if t.lower().startswith(("退出", "quit"))]
            if not (cont and quit_):
                continue
            if user32.IsZoomed(w.handle):
                user32.ShowWindow(w.handle, 9)                # 先还原，再点「继续」
            log(f"[error] ERP 未经处理的异常框（{step}）：表单没加载好，点「继续」（绝不点退出），本单放弃重开")
            capture(step or "异常框", w, [], ["继续"])
            win32gui.SendMessage(cont[0], 0x00F5, 0, 0)    # BM_CLICK：只点「继续」
            time.sleep(1.0)
            FORM_RELOAD = True
            hit += 1
        except Exception:
            continue
    return hit


def _click_rect_center(rect):
    left, top, right, bottom = rect
    keys.click((left + right) // 2, (top + bottom) // 2, 0.8)


def _db_error_boxes():
    hs = []
    try:
        win32gui.EnumWindows(lambda h, a: a.append(h) if win32gui.IsWindowVisible(h)
                             and win32gui.GetWindowText(h) == "Database Error" else None, hs)
    except Exception:
        pass
    return hs


def _click_db_error_ok():
    for h in _db_error_boxes():
        try:
            btn = (win32gui.FindWindowEx(h, 0, "Button", "确定") or win32gui.FindWindowEx(h, 0, "Button", "OK"))
            if btn:
                win32gui.SendMessage(btn, 0x00F5, 0, 0)
        except Exception:
            continue


def database_down(probe_seconds=25):
    """ERP 连不上数据库：点掉「Database Error」后 probe_seconds 内又弹出 = 仍然断着（2026-11-25 实测每 10 秒弹一次）。"""
    if not _db_error_boxes():
        return False
    _click_db_error_ok()
    deadline = time.time() + probe_seconds
    while time.time() < deadline:
        time.sleep(2)
        if _db_error_boxes():
            return True
    return False


def wait_database(max_hours=6.0):
    """R-74：ERP 断库时不录票（每张都会 edit form did not open），每分钟点掉错误框，连续 5 分钟不再弹出才继续。
    返回是否恢复。只点「确定」，不重启 ERP（重启要登录）。"""
    if not database_down():
        return True
    log("[net] ERP 连不上数据库（Database Error: Unable to connect to the SQL Server），暂停录票等待恢复")
    start = time.time()
    clean_since = None
    while time.time() - start < max_hours * 3600:
        _click_db_error_ok()
        time.sleep(30)
        if _db_error_boxes():
            clean_since = None
        else:
            clean_since = clean_since or time.time()
            if time.time() - clean_since >= 300:
                log(f"[net] 数据库错误框连续 5 分钟不再弹出，判定已恢复（等了 {int((time.time() - start) / 60)} 分钟）")
                return True
        time.sleep(30)
    log(f"[net] 等了 {max_hours} 小时数据库仍未恢复")
    return False


_NOT_CONFIRM = set()

# 「Close the application?」确认框在屏幕上的位置：主屏正中（1920×1080 / DPI 125%，2026-12-05 实测：
# 标题 Confirm (896,458)、正文 (933,520)、Close (902,581)、Cancel (1039,581)）
CONFIRM_REGION = (560, 380, 1360, 700)
_CONFIRM_SCREEN = {"at": 0.0}


def _close_confirm_on_screen(step="", force=False):
    """直接看屏幕中部认「Close the application?」，认到就点 OCR 读到的 Cancel 位置，绝不点 Close。

    2026-12-05 实测：AI 识别完 ERP 闲置太久后弹了这个框，88 张票每张都「edit form did not open」空转失败。
    原来按窗口找：框画在 ERP 两个常驻的全屏无标题窗口里，第一次检查时还没弹框就被记进 _NOT_CONFIRM，
    之后再不复查；整窗原尺寸 OCR 也认不稳。这里只截屏幕中部放大 2 倍再认（实测稳定认出）。
    平时最多 15 秒查一次；force=True（开新单前、表单打不开时）每次都查。返回是否点掉了。"""
    # R-102（2026-12-06 分段计时实测）：录票中每次 OCR 约 2~3s，一票被调 34~48 次、累计 67~82s。
    # 这个框只在闲置很久或网络报错之后弹：刚处理过弹窗的 2 分钟内照旧每 15s 查，平时 60s 查一次；force 每次都查。
    recent = time.time() - _CONFIRM_SCREEN.get("dialog_at", 0.0) < 120
    if not force and time.time() - _CONFIRM_SCREEN["at"] < (15 if recent else 60):
        return False
    _CONFIRM_SCREEN["at"] = time.time()
    engine = _ocr_engine()
    if engine is None:
        return False
    try:
        from PIL import ImageGrab
        left, top, right, bottom = CONFIRM_REGION
        img = ImageGrab.grab(bbox=CONFIRM_REGION).convert("RGB")
        img = img.resize((img.width * 2, img.height * 2))
        tokens = engine.recognize(img, 1)
    except Exception as exc:
        log(f"[warn] 检查「Close the application?」确认框失败：{type(exc).__name__}: {exc}")
        return False
    # 2026-12-07 凌晨实测：OCR 把一句拆成 'Close' + ' the application?' 两段，逐段找永远找不到，
    # 确认框挡了 ERP，检查连跑 4 张全部「窗口未切到前台」。拼起来再找
    joined = " ".join(" ".join((t.text or "").lower().split()) for t in tokens)
    if "close the application" not in " ".join(joined.split()):
        return False
    for t in tokens:
        if (t.text or "").strip().lower() == "cancel":
            x0, y0, x1, y1 = t.box
            x = left + int((x0 + x1) / 2 * (right - left))
            y = top + int((y0 + y1) / 2 * (bottom - top))
            # 2026-12-07 凌晨实测：前台是别的窗口（Radmin 小弹窗）时第一下只把框激活，第二下才点掉。
            # 点完复查，还在就再点，最多 3 下；只点 OCR 认到的 Cancel 坐标，绝不按回车（焦点框在 Close 上）
            for n in range(1, 4):
                log(f"[warn] ERP「Close the application?」确认框（{step}）：第 {n} 次点 Cancel ({x},{y})，绝不点 Close")
                keys.click(x, y, 1.0)
                time.sleep(1.5)
                try:
                    shot = ImageGrab.grab(bbox=CONFIRM_REGION).convert("RGB")
                    shot = shot.resize((shot.width * 2, shot.height * 2))
                    again = " ".join(" ".join((k.text or "").lower().split()) for k in engine.recognize(shot, 1))
                except Exception:
                    return True
                if "close the application" not in " ".join(again.split()):
                    return True
            log(f"[warn] 点了 3 次 Cancel，「Close the application?」还在（{step}）")
            return True
    log(f"[warn] 屏幕上有「Close the application?」确认框（{step}），但没认出 Cancel 按钮，不点")
    return False


def dismiss_close_app_confirm(step="", force=False):
    """ERP 自绘的「Confirm / Close the application?」确认框（Close / Cancel 两个按钮）→ 只点 Cancel。

    用户 2026-11-24 说明：ERP 开着很久没录票时，偶尔先弹网络错误框，点掉后跳出这个确认框，
    必须选 Cancel，否则（点 Close 或不处理）整个 ERP 会被关掉。它横跨整屏、不是 #32770，drain_dialogs 认不出。
    认法依次：Win32 子控件文字 → UIA 控件名 → 本地 OCR（框里同时有 Close the application 和 Cancel）。
    绝不点 Close。返回是否点掉了。【推断】控件结构未实测，三种认法都按「Cancel 文字的位置」点。"""
    pids = erp_pids()
    for w in windows():
        try:
            if pids and w.process_id() not in pids:
                continue
            title = w.window_text() or ""
            if any(k in title for k in _BIG_WINDOWS):
                continue
            rect = win32gui.GetWindowRect(w.handle)
            width = rect[2] - rect[0]
            children = []
            win32gui.EnumChildWindows(w.handle, lambda c, acc: acc.append(c), children)
            if len(children) > 40:
                continue
            labels = {c: (win32gui.GetWindowText(c) or "").strip() for c in children}
            joined = (title + " " + " ".join(labels.values())).lower()
            cancel_rect = None
            if "close the application" in joined:
                for c, t in labels.items():
                    if t.lower() in ("cancel", "取消"):
                        cancel_rect = win32gui.GetWindowRect(c)
                        break
            if cancel_rect is None and w.handle in _NOT_CONFIRM:
                continue                      # 这个窗口已用 UIA/OCR 看过不是确认框，别每次弹窗检查都重看
            if cancel_rect is None and ("confirm" in title.lower() or width >= 1000):
                _NOT_CONFIRM.add(w.handle)
                try:
                    from pywinauto.uia_element_info import UIAElementInfo
                    from pywinauto.controls.uiawrapper import UIAWrapper
                    root = UIAWrapper(UIAElementInfo(w.handle))
                    names = [(d.element_info.name or "", d) for d in root.descendants()[:80]]
                    if any("close the application" in n.lower() for n, _ in names):
                        for n, d in names:
                            if n.strip().lower() == "cancel":
                                r = d.rectangle()
                                cancel_rect = (r.left, r.top, r.right, r.bottom)
                                break
                except Exception:
                    pass
            # 整窗原尺寸 OCR 已移除：认不稳，且被 _NOT_CONFIRM 缓存后永不复查（2026-12-05 实测漏掉），
            # 改由循环结束后的 _close_confirm_on_screen 只看屏幕中部
            if cancel_rect is None:
                continue
            _NOT_CONFIRM.discard(w.handle)
            log(f"[warn] ERP「Close the application?」确认框（{step}）：点 Cancel，绝不点 Close")
            capture(step or "关闭确认框", w, ["Close the application?"], ["Cancel"])
            _click_rect_center(cancel_rect)
            time.sleep(1.0)
            return True
        except Exception:
            continue
    return _close_confirm_on_screen(step, force=force)


# Register 页「Add New VAT Purchase Bill」按钮中心（1920×1080 / DPI 125%，R-32 实测）与文字所在区域
ADD_NEW_POINT = (950, 957)
ADD_NEW_TEXT_REGION = (800, 935, 1100, 985)


def add_new_blocker(check_text=True):
    """开单前预检：Add New 现在点得到吗？返回挡住的原因，空串 = 点得到。只读，不点击。

    用户 2026-12-05：ERP 闲置后弹「Close the application?」，点 Add New 白点，88 张一直跳过。要开工前先确认能点。
    认法（实测）：问系统 Add New 那个点最上层是哪个窗口——正常是 ERP 主窗口；
    弹确认框时是 ERP 新开的两个全屏无标题窗口（框和遮罩），根窗口就不是主窗口了。
    check_text=True 时再在按钮位置认一下「Add New」，防止停在别的页面上。"""
    reg = find("VAT Purchase Register")
    if reg is None:
        return "找不到 VAT Purchase Register 窗口（ERP 没开，或不在 Register 页）"
    try:
        if not user32.IsWindowEnabled(reg.handle):
            return "Register 窗口被模态框锁住（不可用）"
        hit = win32gui.WindowFromPoint(ADD_NEW_POINT)
        root = win32gui.GetAncestor(hit, 2)              # GA_ROOT
        if root != win32gui.GetAncestor(reg.handle, 2):
            title = (win32gui.GetWindowText(root) or "").strip() or "（无标题）"
            return f"Add New 被别的窗口挡住：{title[:40]} / {win32gui.GetClassName(root)[:40]}"
    except Exception as exc:
        return f"检查 Add New 失败：{type(exc).__name__}: {exc}"
    if check_text and _ocr_engine() is not None:
        try:
            from PIL import ImageGrab
            img = ImageGrab.grab(bbox=ADD_NEW_TEXT_REGION).convert("RGB")
            img = img.resize((img.width * 2, img.height * 2))
            words = " ".join(t.text or "" for t in _ocr_engine().recognize(img, 1)).lower()
            if "add new" not in words.replace("  ", " "):
                return f"按钮位置没看到「Add New」（读到：{words[:40] or '空'}），可能不在 Register 页"
        except Exception as exc:
            log(f"[warn] 认 Add New 文字失败（不阻断）：{type(exc).__name__}: {exc}")
    return ""


def ensure_add_new_ready(step, rounds=3, check_text=True):
    """预检 Add New 点得到；点不到就清障（关确认框、清弹窗、等断库恢复）再查，最多 rounds 轮。
    返回最后仍挡住的原因，空串 = 可以点。"""
    reason = ""
    for attempt in range(1, rounds + 1):
        reg = find("VAT Purchase Register")
        if reg is not None:
            try:
                activate(reg, maximize=True)
            except Exception:
                pass
            time.sleep(0.8)
        reason = add_new_blocker(check_text=check_text)
        if not reason:
            if attempt > 1:
                log(f"[info] {step}：清障后 Add New 可以点了（第 {attempt} 次检查）")
            return ""
        log(f"[warn] {step}：Add New 现在点不到——{reason}；清障后再查（{attempt}/{rounds}）")
        dismiss_close_app_confirm(step, force=True)
        try:
            clear_blockers(step)
        except Exception:
            pass
        if database_down():
            wait_database(max_hours=0.5)
        time.sleep(3)
    return reason


def ensure_form_usable(stage):
    """开单之后、上传之前的检查点：出现过异常框就放弃本单、整张重来（上传前放弃不会占用凭证号）。"""
    dismiss_exception_dialogs(stage)
    if FORM_RELOAD:
        raise FormBroken(f"表单加载失败（弹过未经处理的异常框，{stage}），放弃后重开新表单")


def _pick_dialog_button(title, texts, buttons):
    """返回 (按钮, 备注)。备注非空表示要额外记日志。"""
    joined = f"{title} {' '.join(texts)}".lower()
    if any(k in joined for k in DIALOG_SKIP):
        return None, "skip"
    if any(k in joined for k in DIALOG_NO_TOUCH):
        # 「退出」会直接杀掉 ERP；先点「继续」把异常框收掉，再让上层关单重开。
        cont = next((b for b in buttons
                     if (b.window_text() or "").strip().lower().startswith(("继续", "continue"))), None)
        return (cont or (buttons[0] if buttons else None)), "dotnet"
    if any(k in joined for k in DIALOG_SOFT_ERROR):
        ok = next((b for b in buttons if (b.window_text() or "").strip().lower() in ("确定", "ok")), None)
        return (ok or (buttons[0] if buttons else None)), "dbnull"
    pick = None
    for button in buttons:
        label = (button.window_text() or "").strip().lower()
        if "cancel" in label or "取消" in label:
            pick = button
            break
    if pick is None and buttons:
        pick = buttons[0]
    note = ""
    if any(k in joined for k in DIALOG_WARN):
        note = "register"
    return pick, note


def _is_file_dialog(box) -> bool:
    """附件文件选择框：有 Edit(1148) 的 #32770，交给附件流程自己处理。"""
    try:
        for child in box.descendants():
            if child.class_name() == "Edit" and child.control_id() == 1148:
                return True
    except Exception:
        pass
    return False


def drain_dialogs(step):
    """处理全部 #32770 弹窗，返回收集到的文本片段，供调用方判断弹窗类型。

    先快速筛出 #32770 再判断 ERP 归属：绝大多数调用根本没有弹窗，
    每次都枚举进程 + 表单窗口纯属浪费（实测每个字段多花 3~5s，一票十几个字段）。
    """
    # ERP 自绘的「未经处理的异常」框不是 #32770，单独认（只点「继续」，见 dismiss_exception_dialogs）
    dismiss_exception_dialogs(step)
    dismiss_close_app_confirm(step)
    restore_maximized_dialogs()
    boxes = []
    for w in windows():
        try:
            if w.class_name() == "#32770" and w.is_visible():
                boxes.append(w)
        except Exception:
            continue
    if not boxes:
        # 没有标准弹窗就直接返回。自绘弹窗（DevExpress）本来只截图不点击，
        # 为了它每次输入都枚举整桌面不值得——实测每个字段多花 3~5s。
        return []
    collected = []
    pids = erp_pids()
    form = erp_form() if CAPTURE_ON else ""
    for box in boxes:
        try:
            if pids and box.process_id() not in pids:
                # 不是 ERP 的窗口：不点、不读。顺手记一笔被忽略的标准对话框，
                # 便于事后确认过滤没有误伤真正该处理的弹窗。
                if box.class_name() == "#32770":
                    log(f"[skip] 非 ERP 弹窗已忽略：{(box.window_text() or '')[:40]}")
                continue
            if box.class_name() != "#32770":
                # 自绘弹窗（DevExpress 等）：只记录窗口级信息，绝不点击、不遍历子控件。
                if CAPTURE_ON and looks_like_dialog(box):
                    capture(step, box, form=form)
                continue
        except Exception:
            continue
        if _is_file_dialog(box):
            # 附件文件选择框：不记录、不点击、不关闭（附件流程自己处理）。
            # 原来每 0.4s 记一条 "(no text)"，30 秒刷几十行，把真日志埋了。
            continue
        texts = []
        buttons = []
        for child in box.descendants():
            try:
                cls = child.class_name()
                if cls == "Static" and child.window_text():
                    texts.append(child.window_text())
                elif cls == "Button":
                    buttons.append(child)
            except Exception:
                continue
        joined = " | ".join(texts)
        log(f"弹窗[{step}]：" + (joined[:170] if joined else "(no text)"))
        # 点掉之前先留证：按钮列表只有在窗口还活着的时候才读得到。
        capture(step, box, texts, [b.window_text() for b in buttons], form=form)
        collected.extend(texts)
        m_led = re.search(r"already added in the Chart of Accounts.*?Ledger No:\s*(L\d+)", " ".join(texts), re.S | re.I)
        if m_led:
            # R-76：新建供应商时 ERP 提示同名台账已存在（2026-11-25 实测 107508 → L02258），记下代码改用它
            _EXISTING_LEDGER["code"] = m_led.group(1).upper()
        # "Close the application?" 必须选 Cancel：选 Close 会关掉整个 ERP，丢失当前单据。
        pick, note = _pick_dialog_button(box.window_text() or "", texts, buttons)
        if note == "skip":
            log(f"[skip] 文件选择框交给附件流程处理，不自动关闭（{step}）")
            break
        if note == "dotnet":
            global FORM_RELOAD
            FORM_RELOAD = True
            log(f"[error] .NET 异常框（表单加载失败）：{joined[:60]}；关闭本单并重开")
            if pick is not None:
                pick.click_input()
            time.sleep(0.8)
            continue
        if note == "register":
            log("[warn] Register 列表检索失败（Error on Retrieving VAT Purchase Register），本次忽略")
        if note == "dbnull":
            log("[warn] ERP 内部数据异常框（DBNull 转换失败），已点确定；该票保存后需核对金额与凭证号")
        if pick is not None:
            pick.click_input()
        if looks_like_network(joined):
            _CONFIRM_SCREEN["dialog_at"] = time.time()     # R-102：网络报错后「Close the application?」最常跟着弹
            open_radmin(joined)
        time.sleep(0.8)
    return collected


NET_HINTS = ("unable to connect", "sql server", "network", "timeout",
             "无法连接", "网络", "超时")
_radmin_at = {"at": 0.0}


def looks_like_network(text: str) -> bool:
    low = (text or "").lower()
    return any(h in low for h in NET_HINTS)


def find_radmin_launcher():
    """找 Radmin VPN 的启动入口：公共桌面 / 用户桌面 → 开始菜单 → 安装目录。

    不同机器路径不一样（用户 2026-11-19 明确要求自扫描，不能写死）。
    找不到返回 None。
    """
    candidates = [
        Path("C:/Users/Public/Desktop/Radmin VPN.lnk"),
        Path(os.path.expanduser("~/Desktop/Radmin VPN.lnk")),
        Path("C:/ProgramData/Microsoft/Windows/Start Menu/Programs/Radmin VPN.lnk"),
    ]
    for path in candidates:
        try:
            if path.is_file():
                return path
        except OSError:
            continue
    for root in (Path("C:/ProgramData/Microsoft/Windows/Start Menu"),
                 Path(os.path.expanduser("~/AppData/Roaming/Microsoft/Windows/Start Menu"))):
        try:
            if root.is_dir():
                hit = next(root.rglob("Radmin VPN*.lnk"), None)
                if hit:
                    return hit
        except (OSError, StopIteration):
            continue
    for base in (Path("C:/Program Files"), Path("C:/Program Files (x86)")):
        try:
            if not base.is_dir():
                continue
            for pattern in ("Radmin VPN/*.exe", "Radmin VPN*/**/RadminVPN.exe"):
                hit = next(base.glob(pattern), None)
                if hit:
                    return hit
        except (OSError, StopIteration):
            continue
    return None


def open_radmin(reason: str = "", force: bool = False) -> bool:
    """疑似网络问题：把 Radmin VPN 拉起来，让人一眼看到隧道是否断。

    同一进程 120s 内只尝试一次，避免连续卡顿时反复启动、抢走前台焦点。
    """
    now = time.time()
    if not force and now - _radmin_at["at"] < 120:
        return False
    _radmin_at["at"] = now
    launcher = find_radmin_launcher()
    if launcher is None:
        log("[net] 找不到 Radmin VPN 启动入口，请人工确认隧道状态")
        return False
    log(f"[net] 疑似网络问题（{reason[:40]}），启动 {launcher.name}")
    try:
        os.startfile(str(launcher))
        return True
    except Exception as exc:
        log(f"[net] 无法启动 Radmin VPN：{type(exc).__name__}")
        return False


def network_healthy() -> bool | None:
    """网络盘能写就算通；返回 None 表示没有可判断的依据。"""
    root = Path("Q:\\")
    if not root.exists():
        return None
    probe = root / f".qd-net-probe-{os.getpid()}.tmp"
    try:
        probe.write_bytes(b"probe")
        probe.unlink()
        return True
    except OSError:
        return False


def ensure_network(reason: str = "") -> bool:
    """卡顿时先排本地网络，再排 Radmin 隧道，返回 True 表示做过恢复动作。

    规则（2026-11-19 定）：先看本地网络有没有问题，没问题再看 Radmin 是不是断连。
    只有网络盘实测不可写才拉 Radmin —— 别的原因卡顿拉它没用，还会抢焦点。
    """
    state = network_healthy()
    if state is True:
        return False
    if state is None:
        log(f"[net] 没有网络盘可判断连通性（{reason[:30]}），跳过网络自愈")
        return False
    return open_radmin(reason or "网络盘不可写")


def ping_host(host: str, count: int = 2, timeout: int = 6) -> bool:
    """可选连通性探测；host 为空就跳过。"""
    if not host:
        return True
    import subprocess
    try:
        proc = subprocess.run(["ping", "-n", str(count), "-w", "1500", host],
                              capture_output=True, text=True, timeout=timeout,
                              encoding="mbcs", errors="replace")
        return proc.returncode == 0
    except Exception:
        return False

def handle_dialogs(step):
    return bool(drain_dialogs(step))


def wait_dialog(step, needles, seconds=60.0):
    """轮询等待指定弹窗出现，命中任一关键词即成功并返回 True。

    网络慢时上传/保存的成功框要几十秒才弹（实测表单打开都要 39s），
    一次性 drain 抓不到就误判失败——这是上一批"上传未确认成功"的真因。
    """
    begin = time.time()
    deadline = begin + seconds
    hits = []
    while time.time() < deadline:
        texts = drain_dialogs(step)
        for text in texts:
            if any(n in text for n in needles):
                stamp("dialog_wait", target=step, seconds=round(time.time() - begin, 2),
                      limit=seconds, ok=True)
                return True
        hits.extend(texts)
        if find_any_dialog():
            continue
        time.sleep(1.0)
    if hits:
        log(f"[warn] {step} 只看到其他弹窗：{[h[:40] for h in hits][:4]}")
    stamp("dialog_wait", target=step, seconds=round(time.time() - begin, 2),
          limit=seconds, ok=False)
    return False


UPLOAD_OK = ("Successfully", "بنجاح", "成功")
UPLOAD_FAIL_HINTS = ("fail", "error", "unable", "network", "timeout", "connect",
                     "失败", "错误", "网络", "超时")


def wait_upload_result(step, seconds=60.0, grace=15.0):
    """等明细上传结果，返回 (是否见到成功框, 期间看到的其他弹窗文字)。

    用户 2026-11-23 现场说明：上传后常弹「网络错误 / 上传失败」，但很多时候其实已经传进去了。
    所以见到失败类弹窗只点掉、再多等 grace 秒看成功框，不在这里判死；最终由调用方去读明细核实。
    """
    begin = time.time()
    deadline = begin + seconds
    seen = []
    while time.time() < deadline:
        texts = drain_dialogs(step)
        for text in texts:
            if any(n in text for n in UPLOAD_OK):
                stamp("dialog_wait", target=step, seconds=round(time.time() - begin, 2),
                      limit=seconds, ok=True)
                return True, seen
        seen.extend(texts)
        if any(any(h in t.lower() for h in UPLOAD_FAIL_HINTS) for t in texts):
            log(f"[warn] {step} 弹出失败类提示（已点掉）：{[t[:50] for t in texts][:2]}，"
                f"再等 {grace:.0f}s 看成功框，之后读明细核实")
            deadline = min(deadline, time.time() + grace)
        if find_any_dialog():
            continue
        time.sleep(1.0)
    stamp("dialog_wait", target=step, seconds=round(time.time() - begin, 2),
          limit=seconds, ok=False)
    return False, seen


def upload_evidence(step):
    """上传没见成功框 / Inventory 关不掉时留证：截全屏 + 记下 ERP 所有可见窗口的标题和类名。

    2026-12-07 实测 SINV-DM-2026-24810：上传 7 次都没见成功框、Inventory 关不掉，
    日志里一个弹窗原文都没有、关键时刻也没截图，查不出是什么挡住了。只读，不点任何东西。"""
    try:
        from PIL import ImageGrab
        folder = OUTPUT_DIR / "screens"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{dt.datetime.now():%Y%m%d-%H%M%S}-upload-{re.sub(r'[^0-9A-Za-z]+', '_', step)[:20]}.png"
        ImageGrab.grab(all_screens=True).save(path)
        log(f"[evidence] {step}：已截全屏 {path}")
    except Exception as exc:
        log(f"[evidence] {step}：截图失败 {type(exc).__name__}: {exc}")
    try:
        pids = erp_pids()
        seen = []
        for w in windows():
            try:
                if pids and w.process_id() not in pids or not w.is_visible():
                    continue
                seen.append(f"「{(w.window_text() or '').strip()[:50]}」{w.class_name()[:30]}"
                            + ("" if w.is_enabled() else "(禁用)"))
            except Exception:
                continue
        log(f"[evidence] {step}：ERP 可见窗口 {len(seen)} 个：{'；'.join(seen[:12])}")
    except Exception as exc:
        log(f"[evidence] {step}：枚举窗口失败 {type(exc).__name__}: {exc}")


_BLOCKER_BUTTONS = ("ok", "&ok", "确定", "确定(&o)", "ok(&o)")


def clear_blockers(step, form=None):
    """点了没反应 / 像被吞掉时的第一步：先清掉后台没关的小弹窗（用户 2026-11-23 规定）。

    用户原话：好几次卡住都是因为后台还有一个弹窗（网络错误、保存成功、上传成功）没点掉，
    即使切回了表单，实际上还是被卡住，结果每次都被判失败、留下空票。
    做法：
    1. 先按常规处理所有 ERP 的标准弹窗（#32770）；
    2. 表单被禁用（= 有模态框挡着）时，再找 ERP 的自绘小弹窗，只点 OK / 确定，
       不点 Cancel / Close / Yes（「Close the application?」点错会关掉整个 ERP）。
    返回清掉的弹窗数。
    """
    cleared = len(drain_dialogs(step))
    target = form if form is not None else find("VAT Purchase Edit Form")
    if target is None:
        return cleared
    try:
        blocked = not user32.IsWindowEnabled(target.handle)
    except Exception:
        blocked = False
    if not blocked:
        return cleared
    pids = erp_pids()
    for w in windows():
        try:
            if pids and w.process_id() not in pids:
                continue
            if w.class_name() == "#32770" or not looks_like_dialog(w):
                continue
            title = (w.window_text() or "").strip()
            if "saving" in title.lower() or "ledger account" in title.lower():
                continue                  # 附件保存进度框 / 供应商窗口不是弹窗
            for child in w.descendants():
                label = (child.window_text() or "").strip().lower()
                if label in _BLOCKER_BUTTONS:
                    log(f"[unblock] 表单被弹窗「{title[:40]}」挡住，点「{child.window_text()}」后继续（{step}）")
                    capture(step, w, [], [child.window_text()])
                    child.click_input()
                    cleared += 1
                    time.sleep(0.8)
                    break
        except Exception:
            continue
    try:
        if not user32.IsWindowEnabled(target.handle):
            log(f"[warn] 表单仍被禁用（{step}），可能还有弹窗或 ERP 正忙")
    except Exception:
        pass
    return cleared


def find_any_dialog():
    for w in windows():
        try:
            if w.class_name() == "#32770" and w.is_visible():
                return w
        except Exception:
            continue
    return None


def paste(value):
    win32clipboard.OpenClipboard()
    win32clipboard.EmptyClipboard()
    win32clipboard.SetClipboardText(str(value), win32clipboard.CF_UNICODETEXT)
    win32clipboard.CloseClipboard()
    _GUARD.mark()


def focus_edit_at(win, x, y):
    """把焦点直接设到坐标处的可见 EDIT 控件，成功返回控件对象。

    2026-11-19 实测：鼠标双击经常落空——activate 后焦点在某个 EDIT 上，
    但一次 Tab 就能把焦点甩出表单（到另一个顶层窗口），之后的键盘/点击全丢。
    直接给控件 set_focus 不依赖鼠标位置，比双击稳得多。
    """
    for rect, child in _ledger_edits(win):
        if not (rect.left <= x <= rect.right and rect.top <= y <= rect.bottom):
            continue
        try:
            if not child.is_visible():
                continue
        except Exception:
            continue
        try:
            child.set_focus()
            time.sleep(0.2)
            return child
        except Exception:
            continue
    return None


def set_field(win, x, y, value, step, enter=False, expect=None, strict=True, verify=True):
    """写一个输入框。verify=False 只写不读（提速，用户 2026-11-23 指引）：
    调用方必须在一组字段写完后用 check_field 统一回读，读不对再补写——校验不取消，只是不逐个干等。
    """
    _GUARD.check(step or "输入前")
    handle_dialogs(step or "输入前")
    activate(win)
    # 优先直接给控件设焦点；设不上才退回双击（双击在某些字段/焦点状态下会落空）。
    if focus_edit_at(win, x, y) is None:
        double_click(x, y, 0.35)
    keys.chord("ctrl", "a")
    keys.tap("back")
    paste(value)
    keys.chord("ctrl", "v", pause=0.12)
    if enter:
        keys.tap("enter", 0.2)
        time.sleep(0.15)
    # 不再按 Tab：实测 Tab 会把焦点甩出表单（到另一个顶层窗口），而且会主动触发
    # ERP 整表校验、弹 DBNull 框。下一个字段自己 set_focus 就够，不必靠 Tab 走位。
    handle_dialogs(step or "输入后")
    if not verify:
        return ""
    # 粘贴后 ERP 立即渲染，1.8s 是白等；给 0.9s，读到就直接走。
    want = str(expect if expect is not None else value).strip()
    got = ""
    # ERP 走 Radmin、0.03~0.09 Mbps，粘贴后 0.9s 常常还没渲染完，
    # 校验必然失败走重试，用户看到的就是「粘了又全选删掉再粘一遍」。
    # 给到 4s，读到一致立刻走，正常路径不多花时间（2026-11-20 用户反馈）。
    deadline = time.time() + 4.0
    while time.time() < deadline:
        got = read_near(win, x, y)
        if got.strip() == want:
            break
        # 科目 / 成本中心（strict=False）回读常带名称，永远不等于代码：含代码就算写进去了，不白等满 4s
        if not strict and want and want in got:
            break
        time.sleep(0.2)
    if not strict:
        if not got.strip():
            raise RuntimeError(f"{step} 回读为空")
        return got
    if got.strip() != want:
        # 重试：Ctrl+A 后直接粘贴（粘贴会替换选区），不再 backspace 清空。
        # 清空会先把写好的值抹掉、ERP 重新渲染，反而更慢；
        # 用户看到的「全选删掉再粘一遍」就是这段造成的（2026-11-20 反馈）。
        time.sleep(1.0)
        activate(win)
        if focus_edit_at(win, x, y) is None:
            double_click(x, y, 0.35)
        keys.chord("ctrl", "a")
        time.sleep(0.2)
        paste(value)
        keys.chord("ctrl", "v", pause=0.2)
        time.sleep(1.0)
        if enter:
            keys.tap("enter", 0.3)
            time.sleep(0.8)
        handle_dialogs(step or "重试后")
        got = read_near(win, x, y)
        log(f"[retry] {step} 二次写入，读到 {got!r}")
    if strict and got.strip() != want.strip():
        raise RuntimeError(f"{step} 回读不一致：写入 {want!r}，读到 {got!r}")
    return got


def _set_text_at(x, y, text):
    """直接给坐标处的 EDIT 句柄发 WM_SETTEXT。

    DevExpress 的日期 mask 框：UIA 的 set_edit_text 和键盘注入都可能被忽略，
    但底层 EDIT 句柄收到 WM_SETTEXT 后控件会自己走 mask 解析，这是最后一道兜底。
    """
    try:
        import win32gui
        h = win32gui.WindowFromPoint((int(x), int(y)))
        for _ in range(5):
            if not h:
                break
            if "EDIT" in win32gui.GetClassName(h).upper():
                win32gui.SendMessage(h, 0x000C, 0, str(text))    # WM_SETTEXT
                return True
            h = win32gui.GetParent(h)
    except Exception:
        pass
    return False


def set_date(win, x, y, value, expect, step, direct=False, verify=True):
    """日期写入：**先点掉 DBNull 弹窗，再粘贴**。

    用户 2026-11-21 现场确认的正确顺序：
      1. 写完发票号，ERP 弹 "Operator '-' is not defined for type 'DBNull'"；
      2. 弹窗还在的时候去点日期框，点击会落到弹窗上，后面键盘/粘贴全废
         —— 这就是连续 5 次日期写不进去的真正原因；
      3. 弹窗点掉后 ERP 自动把焦点放到首个日期框（Voucher Date），且已把
         当天日期全选，这时直接 Ctrl+V 覆盖即可，根本不用点输入框。

    direct=True 用于首个日期框（依赖第 3 条）。为防误伤：只有在确实清到
    弹窗时才走「不点击直接粘贴」，否则退回正常点击，避免把日期粘到发票号框里。
    """
    saw_dialog = False
    for _ in range(4):
        collected = handle_dialogs(step or "日期")
        if collected:
            saw_dialog = True
        time.sleep(0.3)
        if not collected:
            break
    if not (direct and saw_dialog):
        activate(win)
        if focus_edit_at(win, x, y) is None:
            click(x, y, 0.45)
            time.sleep(0.25)
        keys.chord("ctrl", "a")
        time.sleep(0.15)
    paste(value)
    keys.chord("ctrl", "v", pause=0.15)
    if not verify:
        # 只写不读（用户 2026-11-23 指引：Other Details 四个字段基本不用等），由调用方统一回读
        time.sleep(0.3)
        handle_dialogs(step or "日期后")
        return ""
    time.sleep(1.0)
    handle_dialogs(step or "日期后")
    got = read_near(win, x, y)
    if got.strip() != str(expect).strip():
        # 兜底：弹窗已清干净，点框 + 全选 + 重粘
        log(f"[retry] {step} 二次输入，上次读到 {got!r}")
        activate(win)
        if focus_edit_at(win, x, y) is None:
            click(x, y, 0.45)
            time.sleep(0.2)
        keys.chord("ctrl", "a")
        time.sleep(0.2)
        paste(value)
        keys.chord("ctrl", "v", pause=0.2)
        time.sleep(1.2)
        got = read_near(win, x, y)
    if got.strip() != str(expect).strip():
        raise RuntimeError(f"{step} 回读不一致：写入 {expect!r}，读到 {got!r}")
    return got


def read_date(win, x, y):
    """读日期框的值：只取**可见**的 TextBoxMaskBox。

    表单里 Purchase Details 和 Other Details 各有一个 DateEdit，坐标完全重叠
    （都是 (338,104)-(568,124)），用坐标读很容易读到隐藏页那个，得到旧值
    误判失败（2026-11-21 实测）。
    """
    best = ""
    for child in win.descendants():
        try:
            r = child.rectangle()
            if not (r.left <= x <= r.right and r.top <= y <= r.bottom):
                continue
            cls = child.class_name()
            if "MaskBox" not in cls and "EDIT" not in cls.upper():
                continue
            if not child.is_visible():
                continue
            text = (child.window_text() or "").strip()
            if text:
                return text
        except Exception:
            continue
    return best or read_near(win, x, y)


def fill_header_dates(form, voucher, inv, sup):
    """按 ERP 的既定交互填三个日期（用户 2026-11-21 现场确认的顺序）。

    1. 发票号粘贴后**不回车**，直接点第一个日期框；
    2. 这一下会弹 DBNull 框，点掉后 ERP 自动把焦点放到该日期框并全选当天；
    3. 直接 Ctrl+V 覆盖，不要再点输入框；
    4. **粘贴后不要立刻回读**——ERP 还没刷新，读到的是旧值。三个日期和供应商
       都填完再统一校验（见 verify_header_dates）。
    """
    plan = [
        (400, 114, voucher, "凭证日期", True),
        (400, 174, inv, "发票日期", False),
        (400, 285, sup, "供货日期", False),
    ]
    # 用户 2026-11-23 指引：Voucher Date 之后不用等，直接 Invoice Date、Supply Date。
    # 只在第一个日期前最大化一次、等一次 DBNull 弹窗；后两个日期只留最小间隔。回读仍在 verify_header_dates 统一做。
    activate(form, maximize=True)
    time.sleep(0.3)
    for x, y, value, step, first in plan:
        if not first:
            try:
                if user32.GetForegroundWindow() != form.handle or user32.IsZoomed(form.handle) == 0:
                    activate(form, maximize=True)        # 被弹窗抢了前台 / 不再最大化时才重新激活
            except Exception:
                activate(form, maximize=True)
        click(x, y, 0.6 if first else 0.3)
        if first:
            # 点第一个日期框触发 DBNull；点掉后焦点自动回到日期框并全选
            for _ in range(10):
                if handle_dialogs(step):
                    break
                time.sleep(0.4)
            time.sleep(0.5)
        else:
            handle_dialogs(step)
            keys.chord("ctrl", "a")
            time.sleep(0.1)
        paste(value.strftime("%d-%m-%Y"))
        keys.chord("ctrl", "v", pause=0.15)
        time.sleep(0.7 if first else 0.3)
    return plan


def _same_date(text, value):
    """日期框回读与目标日期是否同一天。ERP 有时显示 31-Oct-2026，有时显示 31-10-2026（2026-11-25 实测
    40742631 因格式不同被判「回读不一致」失败），按日期比，不按字符串比。"""
    raw = str(text or "").strip()
    want = value.date() if isinstance(value, dt.datetime) else value
    for fmt in ("%d-%b-%Y", "%d-%m-%Y", "%d/%m/%Y", "%d-%B-%Y", "%d.%m.%Y"):
        try:
            return dt.datetime.strptime(raw, fmt).date() == want
        except ValueError:
            continue
    return False


def check_field(win, x, y, value, step, enter=False, contains=False):
    """统一回读一个已写入的字段，不对就补写一次（配合 set_field(verify=False)）。

    contains=True：下拉/科目框回读常带名称（如「L00297 - xxx」），只要包含所写代码就算对。
    """
    want = str(value).strip()
    got = (read_near(win, x, y) or "").strip()
    ok = (want in got) if contains else (got == want)
    if ok:
        return got
    log(f"[retry] {step} 统一回读 {got!r} ≠ {want!r}，补写")
    got = set_field(win, x, y, value, step, enter=enter, strict=not contains)
    if contains and want not in str(got):
        raise RuntimeError(f"{step} 回读不一致：写入 {want!r}，读到 {got!r}")
    return got


def verify_header_dates(form, plan, retries: int = 2):
    """三个日期都填完之后统一校验；不符才补写，避免边填边读误判。"""
    for x, y, value, step, _first in plan:
        expect = value.strftime("%d-%b-%Y")
        got = read_date(form, x, y)
        if not got.strip():
            # 读回值为空是读取层的问题，不代表没写进去（2026-11-21 实测：
            # 粘贴成功了，但坐标处读不到文本）。这里不阻断。
            # 注意：保存前的金额勾稽（check_line_amounts）只核金额，查不出日期写错；
            # 日期读不到时只能靠日志这条 warn 事后核对（2026-11-22 更正 R-17 的旧说法）。
            log(f"[warn] {step} 读不到回读值，按已写入处理（应为 {expect}）")
            continue
        for _ in range(retries):
            if got.strip() == expect.strip() or _same_date(got, value):
                break
            log(f"[warn] {step} 回读 {got!r} ≠ {expect!r}，补写")
            activate(form, maximize=True)
            click(x, y, 0.5)
            time.sleep(0.35)
            keys.chord("ctrl", "a")
            time.sleep(0.15)
            paste(value.strftime("%d-%m-%Y"))
            keys.chord("ctrl", "v", pause=0.2)
            time.sleep(1.2)
            got = read_date(form, x, y)
        if got.strip() != expect.strip() and not _same_date(got, value):
            raise RuntimeError(f"{step} 回读不一致：写入 {expect!r}，读到 {got!r}")
    log("[info] 三个日期已写入并校验通过")


# Purchase Details 页表头区域（1920×1080，DPI 125%，表单最大化，实测截图）：发票号、三个日期、供应商代码都在这块
PURCHASE_HEADER_BOX = (0, 70, 1340, 305)


def _header_tokens():
    """Purchase Details 表头截图 OCR 的文字块列表；OCR 不可用返回 None。"""
    engine = _ocr_engine()
    if engine is None:
        return None
    try:
        from PIL import ImageGrab
        img = ImageGrab.grab(bbox=PURCHASE_HEADER_BOX).convert("RGB")
        img = img.resize((int(img.width * 1.5), int(img.height * 1.5)))
        return [t.text or "" for t in engine.recognize(img, 1)]
    except Exception as exc:
        log(f"[warn] Purchase Details 截图识别失败：{type(exc).__name__}: {exc}")
        return None


# 发票号短于这个长度时，拼起来的整段文字里很容易「碰巧包含」（如 20 ⊂ 2026、387 ⊂ PUR-2026-020387），
# 必须有一个文字块恰好等于票号才算填上（R-98）
INVOICE_SUBSTRING_MIN = 6


def _norm_code(text):
    return re.sub(r"[^0-9A-Z]", "", str(text or "").upper())


def _invoice_on_header(tokens, number) -> bool:
    want = _norm_code(number)
    if not want:
        return True
    if any(_norm_code(t) == want for t in tokens or []):
        return True
    return len(want) >= INVOICE_SUBSTRING_MIN and want in _norm_code("".join(tokens or []))


def _header_missing(text, number, supplier, plan, tokens=None):
    norm = re.sub(r"[^0-9A-Z]", "", str(text or "").upper())
    missing = []
    if tokens is not None:
        if not _invoice_on_header(tokens, number):
            missing.append("发票号")
    elif re.sub(r"[^0-9A-Z]", "", str(number).upper()) not in norm:
        missing.append("发票号")
    if supplier and re.sub(r"[^0-9A-Z]", "", str(supplier).upper()) not in norm:
        missing.append("供应商代码")
    for _x, _y, value, step, _first in plan:
        cands = {value.strftime("%d%b%Y").upper(), value.strftime("%d%m%Y")}
        if not any(c in norm for c in cands):
            missing.append(step)
    return missing


def verify_purchase_details(form, number, supplier, plan):
    """切到 Other Details 之前截图核对 Purchase Details 页：发票号、三个日期、供应商代码都填上、填对。
    用户 2026-11-24 重申（之前说过又犯了）。缺的补写一次再截图核对，仍缺就停下本票（还没上传，不占凭证号）。"""
    activate(form, maximize=True)
    time.sleep(0.5)
    tokens = _header_tokens()
    if tokens is None:
        log("[warn] 本地 OCR 不可用，Purchase Details 无法截图核对，按回读结果继续")
        return
    text = " ".join(tokens)
    missing = _header_missing(text, number, supplier, plan, tokens=tokens)
    if not missing:
        log("[info] Purchase Details 截图核对通过：发票号、三个日期、供应商代码都已填对")
        return
    log(f"[warn] Purchase Details 截图核对缺：{'、'.join(missing)}，补写后再核对")
    invoice_rewritten = False
    if "发票号" in missing:
        # R-102（12-06 实测 4/4 张首写后截图都没有发票号）：先只写不读，下面再截图核对；
        # 截图仍认不出才走逐字回读的老路径（strict，写不进去直接抛错）
        set_field(form, 150, 174, number, "发票号", verify=False)
        time.sleep(0.8)
        if not _invoice_on_header(_header_tokens() or [], number):
            set_field(form, 150, 174, number, "发票号")
            invoice_rewritten = True
    for x, y, value, step, _first in plan:
        if step in missing:
            # 与 verify_header_dates 同一补写法：点框、全选、粘 dd-MM-yyyy（表头掩码）
            activate(form, maximize=True)
            click(x, y, 0.5)
            time.sleep(0.35)
            keys.chord("ctrl", "a")
            time.sleep(0.15)
            paste(value.strftime("%d-%m-%Y"))
            keys.chord("ctrl", "v", pause=0.2)
            time.sleep(1.2)
    if "供应商代码" in missing and supplier:
        set_field(form, 660, 114, supplier, "供应商代码")
        keys.tap("enter", 0.4)
        time.sleep(1.0)
        handle_dialogs("供应商代码补写后")
    time.sleep(0.8)
    again = _header_tokens() or []
    still = _header_missing(" ".join(again), number, supplier, plan, tokens=again)
    if invoice_rewritten:
        still = [m for m in still if m != "发票号"]      # 已由 set_field 逐字回读确认
    if still:
        raise RuntimeError(f"Purchase Details 截图核对不通过：{'、'.join(still)} 没填对（未上传，本票放弃）")
    log("[info] Purchase Details 补写后截图核对通过")


# Other Details 页（1920×1080，DPI 125%，表单最大化）。【推断】按 12-06 截图 20261206-030851-5254.png 量得，
# 首次实跑后按日志「Other Details 截图」校准。截图范围与两个日期框的屏幕范围 (x0, x1, y0, y1)
OTHER_DETAILS_BOX = (0, 90, 1220, 195)
OTHER_DATE_SPANS = {"生效日期": (41, 323, 92, 132), "到期日期": (334, 618, 92, 132)}


def _other_date_tokens():
    """截 Other Details 表头，返回 [(文字, 屏幕中心 x, 屏幕中心 y)]；OCR 不可用返回 None。"""
    engine = _ocr_engine()
    if engine is None:
        return None
    try:
        from PIL import ImageGrab
        x0, y0, x1, y1 = OTHER_DETAILS_BOX
        img = ImageGrab.grab(bbox=OTHER_DETAILS_BOX).convert("RGB")
        img = img.resize((int(img.width * 1.5), int(img.height * 1.5)))
        out = []
        for t in engine.recognize(img, 1):
            b = getattr(t, "box", None) or [0, 0, 0, 0]
            out.append((t.text or "", x0 + (b[0] + b[2]) / 2 * (x1 - x0), y0 + (b[1] + b[3]) / 2 * (y1 - y0)))
        return out
    except Exception as exc:
        log(f"[warn] Other Details 截图识别失败：{type(exc).__name__}: {exc}")
        return None


def other_dates_missing(tokens, dates):
    """dates = [(步骤名, 期望文字 dd-MMM-yyyy)]；返回在对应框位置上没认出期望值的步骤名。"""
    missing = []
    for step, text in dates:
        x0, x1, y0, y1 = OTHER_DATE_SPANS[step]
        want = _norm_code(text)
        if not any(_norm_code(s) == want and x0 <= cx <= x1 and y0 <= cy <= y1 for s, cx, cy in tokens or []):
            missing.append(step)
    return missing


def verify_other_dates(form, dates):
    """R-100：两个日期按原节奏写完不逐个回读，四个字段都写完后截一次图按位置核对；
    认不出的走逐个回读补写的老路径（set_date verify=True，写不进去就抛错）。OCR 不可用时直接 UIA 回读。
    dates = [(x, y, 期望文字, 步骤名)]"""
    activate(form, maximize=True)
    time.sleep(0.5)
    tokens = _other_date_tokens()
    if tokens is None:
        verify_other_details(form, dates, [])
        return
    missing = other_dates_missing(tokens, [(step, text) for _x, _y, text, step in dates])
    if not missing:
        log("[info] Other Details 截图核对通过：生效日期、到期日期都已填对")
        return
    log(f"[warn] Other Details 截图没认出：{'、'.join(missing)}（截到：{' | '.join(s for s, _x, _y in tokens)[:120]}），逐个回读补写")
    for x, y, text, step in dates:
        if step in missing:
            set_date(form, x, y, text, text, step)


def verify_other_details(form, dates, lookups):
    """Other Details 四个字段写完后统一回读：日期必须完全一致；科目 / 成本中心回读包含所写代码即可。
    不一致就补写一次（补写走逐个回读的老路径），补写后仍不对就抛错，绝不带错值保存。"""
    time.sleep(0.5)
    for x, y, text, step in dates:
        got = (read_date(form, x, y) or "").strip()
        if got == text:
            continue
        log(f"[retry] {step} 统一回读 {got!r} ≠ {text!r}，补写")
        set_date(form, x, y, text, text, step)
    for x, y, code, step in lookups:
        got = (read_near(form, x, y) or "").strip()
        if not got:
            log(f"[retry] {step} 统一回读为空，补写")
            set_field(form, x, y, code, step, enter=True, strict=False)
        elif str(code).strip() not in got:
            # 回读有值但不含所写代码：可能是名称显示，和旧逻辑一样只要非空即放行，但记下来便于核对
            log(f"[info] {step} 回读 {got[:40]!r}（不含代码 {code}，ERP 可能显示名称）")
    log("[info] Other Details 四个字段已统一回读核对")


def _other_details_active(form):
    """Other Details 页的生效日期框 (45,104)-(299,124) 可见，即已切到该页。"""
    for rect, child in _ledger_edits(form):
        if rect.left <= 170 <= rect.right and rect.top <= 111 <= rect.bottom:
            try:
                if child.is_visible():
                    return True
            except Exception:
                pass
    return False


def select_form_tab(form, name):
    """切到 Edit Form 的 Other Details 页签，成功返回 True。

    页签是 DevExpress 自绘：UIA 枚举一次要 120s（整棵树），不可用；
    按坐标点 (254,55) 又落在页签与内容区的分界线上，点击被 TabPage 吃掉。
    实测 (249,51) 有效，点完用生效日期框的可见性验证，失败重试，
    绝不在错误的页上继续填字段（否则生效日期会写进别的框）。
    """
    if (name or "").strip().lower() != "other details":
        return False
    for attempt in range(4):
        # 每次重试前重新最大化：日期校验里的点击可能把表单弄成非最大化，
        # 坐标 (249,51) 就会落到别处，页签永远点不中（2026-11-21 实测）。
        activate(form, maximize=True)
        time.sleep(0.4)
        click(249, 51, 1.8)
        time.sleep(1.5)
        # 2026-11-24 实测回退：改成「轮询看到生效日期框就走」后，点一次就判切过去，但生效日期写不进去
        # （Delta-DEMO-INV-09、GAMMA-2026-00673 连续失败，读到当天日期）。原来每票第 1 次判未生效、
        # 再点第 2 次，那第 2 次才让页签真正生效。恢复原写法，不许再改成轮询提前返回。
        if _other_details_active(form):
            return True
        log(f"[warn] 第 {attempt + 1} 次切页签未生效，重试")
    return False


def open_menu(button_xy, popup_part, index, total, wait=1.6):
    before = set()
    for w in windows():
        try:
            before.add(w.handle)
        except Exception:
            continue
    click(*button_xy, 1.4)
    # 慢机器上菜单要几秒才弹出来，单次扫描会误判"菜单未弹出"，这里轮询 6s
    deadline = time.time() + 6.0
    popup = None
    while time.time() < deadline:
        best = 0
        for w in windows():
            try:
                if w.handle in before:
                    continue
                cls = w.class_name()
                if "SysShadow" in cls or "WindowsForms10.Window" not in cls:
                    continue
                r = w.rectangle()
                area = r.width() * r.height()
                if 80 < r.height() < 500 and r.width() > 100 and area > best:
                    popup = w
                    best = area
            except Exception:
                continue
        if popup is not None:
            break
        time.sleep(0.3)
    if popup is None:
        return False
    r = popup.rectangle()
    row = r.height() / float(total)
    x = r.left + 150
    y = int(r.top + row * (index - 0.5))
    click(x, y, wait)
    return True


GROUPS = ["Goods", "Services", "Rental Services", "Technical Services",
          "Project Support Services", "Equipments Spare Parts", "Goods2", "Material"]

# Goods 组上传无响应（实测：点 Upload 后无成功弹窗、明细不进凭证），统一按 Material 处理。
GROUP_ALIAS = {"Goods": "Material"}


def read_group_uia(inv):
    """用 UIA 读 txtGSGroup。

    直接绑定 hwnd 构造 UIAWrapper，绕开 Desktop(backend="uia").window(...) 的桌面枚举
    ——后者单次 30s+，是单票最大的单点开销。
    """
    try:
        from pywinauto.uia_element_info import UIAElementInfo
        from pywinauto.controls.uiawrapper import UIAWrapper
        wrapper = UIAWrapper(UIAElementInfo(inv.handle))
        return wrapper.child_window(auto_id="txtGSGroup").window_text().strip()
    except Exception:
        return None


def invoke_named_button(win, names, tries=2):
    """优先用 UIA 直接 invoke 按钮：窗口没最大化时坐标点击会打偏。"""
    try:
        from pywinauto.uia_element_info import UIAElementInfo
        from pywinauto.controls.uiawrapper import UIAWrapper
        wrapper = UIAWrapper(UIAElementInfo(win.handle))
        for _ in range(tries):
            for btn in wrapper.descendants(control_type="Button"):
                try:
                    label = (btn.element_info.name or "").strip()
                except Exception:
                    continue
                if label in names:
                    try:
                        btn.invoke()
                    except Exception:
                        btn.click_input()
                    return True
            time.sleep(0.6)
    except Exception:
        pass
    return False


def cleanup_leftovers(stage="", raise_if_left=False):
    """录票前后确认没有残留窗口：Edit Form / Inventory / Document Viewer / 模态框。

    上一张没关干净，下一张会点到别的窗口（误读到别人的表单），必须"先关再继续"。
    """
    closed = []
    for part, closer in (("Inventory List to Upload", "inventory"),
                         ("Document Viewer", "viewer"),
                         ("VAT Purchase Edit Form", "form")):
        win = find(part)
        if win is None:
            continue
        try:
            if closer == "inventory":
                if not invoke_named_button(win, {"Back", "返回"}):
                    close_inventory(win)
            elif closer == "viewer":
                invoke_named_button(win, {"Close", "关闭"})
            else:
                # 放弃残留表单：WM_CLOSE 会被 ERP 当保存，只能用 Back（见 discard_form）；可能不止一个
                discard_all_forms()
            closed.append(part)
        except Exception as exc:
            log(f"[warn] 清理 {part} 失败：{type(exc).__name__}")
    drain_dialogs("清场")
    # Back 退出后表单要 5~15s 才真正消失，不能立刻判"残留"
    for _ in range(30):
        if not any(find(p) is not None for p in
                   ("Inventory List to Upload", "Document Viewer", "VAT Purchase Edit Form")):
            break
        time.sleep(0.5)
    left = [p for p in ("Inventory List to Upload", "Document Viewer", "VAT Purchase Edit Form")
            if find(p) is not None]
    if closed:
        log(f"[warn] {stage} 发现残留已清理：{'、'.join(closed)}")
    if left:
        log(f"[error] {stage} 清场后仍残留：{'、'.join(left)}")
        if raise_if_left:
            raise RuntimeError(f"窗口残留未清理：{'、'.join(left)}")
    return not left


class StagingResidue(RuntimeError):
    """Inventory 暂存表里有上一张残留的明细：程序清不空（只有一次成功上传才会清掉），粘贴后会连残留一起上传。
    后面每张都会遇到同样的残留，所以整批停下等人处理（无人值守也不跳过继续）。"""


# Inventory 暂存表数据区（1920×1080，DPI 125%，窗口最大化；Stock Group 框在 y 68~96，表格在它下面）。
# 【推断】范围按 Stock Group 框位置估算，尚未用 Inventory 页截图核对，首次实跑后要按日志里的 OCR 文字校准。
INVENTORY_GRID_BOX = (40, 190, 1900, 900)


def staging_residue_text():
    """截 Inventory 暂存表数据区，本地 OCR，返回「像明细数据」的文字；空表返回 ""；OCR 不可用返回 None。
    只认含 1~9 数字的片段（商品代码 1-000081、数量、单价）：表头列名是纯字母、空表合计是 0，
    都不会误判成残留——误判会让每张票都停下，宁可漏判（漏判时还有上传后明细行数比对兜底）。"""
    engine = _ocr_engine()
    if engine is None:
        return None
    try:
        from PIL import ImageGrab
        img = ImageGrab.grab(bbox=INVENTORY_GRID_BOX).convert("RGB")
        texts = [t.text or "" for t in engine.recognize(img, 1)]
        log(f"粘贴前暂存表 OCR：{' | '.join(texts)[:200] or '（空）'}")
        tokens = [x for x in texts if re.search(r"[1-9]", x)]
        return " ".join(tokens) if len(tokens) >= 2 else ""
    except Exception as exc:
        log(f"[warn] Inventory 暂存表截图识别失败：{type(exc).__name__}: {exc}")
        return None


def click_attach_pdf():
    """点 Document Viewer 的 Attach PDF，唤出「Please select the PDF Document to Attach」选文件框。
    先用真实鼠标点击（2026-11-24 实测：无障碍接口 invoke 点了没反应，选文件框一直不出来，
    INV-003884 / CS38176 因此缺附件），点不到再退回 invoke。返回是否点到了按钮。"""
    btn = find_attach_pdf_button()
    if btn is None:
        return False
    viewer = find("Document Viewer")
    if viewer is not None:
        try:
            activate(viewer)
        except Exception:
            pass
    try:
        btn.click_input()
        return True
    except Exception:
        pass
    try:
        btn.invoke()
        return True
    except Exception:
        return False


def find_attach_pdf_button():
    """Document Viewer 里重新上传用的 Attach PDF 按钮。"""
    viewer = find("Document Viewer")
    if viewer is None:
        return None
    try:
        from pywinauto.uia_element_info import UIAElementInfo
        from pywinauto.controls.uiawrapper import UIAWrapper
        wrapper = UIAWrapper(UIAElementInfo(viewer.handle))
        for btn in wrapper.descendants(control_type="Button"):
            name = (btn.element_info.name or "").strip()
            if name.lower().startswith("attach"):
                return btn
    except Exception:
        return None
    return None


DETAIL_CLICK = (889, 407)      # 表单明细第 1 行（最大化 1930x1030 实测）
CTX_DELETE_ALL = (116, 106)    # 右键菜单里"Delete All Line Items"相对点击点的偏移
# 明细表一屏只显示 13 行（1920×1080 / DPI 125%，2026-11-22 实测：59 行的 000101 只读到 13 行）。
# 超过一屏时在明细表上滚轮翻页分段读取；每页滚 6 格（用户 2026-11-22 现场给的做法）。
LINES_PER_SCREEN = 13
WHEEL_NOTCHES_PER_PAGE = 6
# Document Viewer 底部按钮（最大化，1920×1080 / DPI 125%，2026-11-19 实测坐标）
VIEWER_SAVE_DOCUMENT = (235, 992)
VIEWER_CLOSE = (535, 992)


def _screen_pixel(x, y):
    """屏幕像素 (R, G, B)；读不到返回 None。"""
    try:
        hdc = user32.GetDC(0)
        try:
            ref = ctypes.windll.gdi32.GetPixel(hdc, int(x), int(y))
        finally:
            user32.ReleaseDC(0, hdc)
    except Exception:
        return None
    if ref < 0 or ref == 0xFFFFFFFF:
        return None
    return (ref & 0xFF, (ref >> 8) & 0xFF, (ref >> 16) & 0xFF)


def _is_yellow(rgb):
    if not rgb:
        return False
    r, g, b = rgb
    return r >= 200 and g >= 160 and b <= 160 and (r - b) >= 60


def _hover(x, y):
    """鼠标不在 (x, y) 才移过去：反复 SetCursorPos 可能被接管检测当成真人操作（推断），能不动就不动。"""
    try:
        if _cursor_pos() == (int(x), int(y)):
            return
    except Exception:
        pass
    keys.move(x, y, 0.2)


# Close 按钮取色点（相对 VIEWER_CLOSE）。2026-11-22 真机校准：原来取 ±30px 落到按钮外（深蓝 / 深灰），
# 按钮已黄仍判未黄白等 120 秒；实测黄色点在 (0,-8)=(252,231,120)、(-30,-6)=(207,196,121)。
# 改为只取中心附近、避开文字行（y 偏上），≥2 点为黄即判变黄。
CLOSE_SAMPLE_OFFSETS = ((0, -8), (-12, -8), (12, -8), (-20, -6), (0, -10))
CLOSE_YELLOW_MIN = 2


def _close_sample(x, y):
    return [_screen_pixel(x + dx, y + dy) for dx, dy in CLOSE_SAMPLE_OFFSETS]


def _close_is_yellow():
    return sum(_is_yellow(c) for c in _close_sample(*VIEWER_CLOSE)) >= CLOSE_YELLOW_MIN


def _wait_hover_yellow(x, y, seconds=60):
    """把鼠标停在按钮上，等它变黄（ERP 处理完成的 hover 态，用户 2026-11-22 规则）。

    取按钮中心附近 5 个点（CLOSE_SAMPLE_OFFSETS），≥2 点为黄即算（2026-11-22 真机校准）。
    每次都把采样颜色写进日志，便于继续校准。
    """
    deadline = time.time() + seconds
    sample = []
    while time.time() < deadline:
        _hover(x, y)
        sample = _close_sample(x, y)
        if sum(_is_yellow(c) for c in sample) >= CLOSE_YELLOW_MIN:
            log(f"[info] Close 按钮已变黄 {sample}")
            return True
        time.sleep(0.7)
    log(f"[warn] Close 按钮未变黄，最后采样颜色 {sample}")
    return False


def _wheel(x, y, notches):
    """在 (x, y) 处滚动鼠标滚轮：notches>0 向下，<0 向上。注入输入，鼠标钩子不会当成人工接管。"""
    user32.SetCursorPos(int(x), int(y))
    time.sleep(0.15)
    step = -120 if notches > 0 else 120
    for _ in range(abs(int(notches))):
        user32.mouse_event(0x0800, 0, 0, step, 0)     # MOUSEEVENTF_WHEEL
        time.sleep(0.12)
    time.sleep(0.8)                                     # 等表格重绘


def read_form_lines(form, timeout=None, retries=None):
    """读表单明细；UIA 在 ERP 高负载时会卡住，因此放到子进程里并加超时。

    实测（2026-11-19）：ERP 空闲时读一次只要 2~3s；但**刚上传完**那几十秒
    ERP 主线程在后台刷新凭证，UIA 请求会一直排队，单次干等 90s 也回不来。
    所以改成「短超时 + 多次重试」：每次 20s，失败等 5s 再来，最多 4 轮。
    正常路径 2~3s 就返回，忙的时候自动等它闲下来。

    返回 rows 列表；全部重试都失败返回 None（调用方据此跳过核对，绝不阻塞批处理）。
    """
    import json as _json
    import os
    import subprocess
    import sys as _sys
    if timeout is None:
        # 正常读一次 2~3s；ERP 忙时 30s 也回不来。给到 60s 再判失败。
        timeout = int(os.environ.get("QUICKDICE_LINES_TIMEOUT", "60"))
    if retries is None:
        # 用户 2026-11-20 定的策略：只读 1 轮，读不到不重试，直接截图交 AI 读。
        retries = int(os.environ.get("QUICKDICE_LINES_RETRIES", "1"))
    script = Path(__file__).resolve().parent / "erp_lines_probe.py"
    for attempt in range(1, retries + 1):
        try:
            proc = subprocess.run([_sys.executable, str(script), str(form.handle)],
                                  capture_output=True, text=True, timeout=timeout,
                                  encoding="utf-8", errors="replace")
        except subprocess.TimeoutExpired:
            log(f"[warn] 读明细第 {attempt}/{retries} 次超时（>{timeout}s），等 5s 重试")
            time.sleep(5)
            continue
        if proc.returncode != 0:
            log(f"[warn] 读取明细失败 code={proc.returncode}：{(proc.stderr or '')[-120:]}")
            return None
        try:
            data = _json.loads(proc.stdout.strip() or "{}")
        except _json.JSONDecodeError:
            return None
        rows = data.get("rows")
        if data.get("seconds") is not None:
            log(f"[perf] 读明细 scope={data.get('scope')} 耗时 {data.get('seconds')}s，{len(rows or [])} 行")
        return rows
    return None


def _norm(text):
    import unicodedata
    text = unicodedata.normalize("NFKC", str(text or "")).casefold()
    return re.sub(r"[^0-9a-z\u0600-\u06ff]+", "", text)


AI_LINES_PROMPT = """你是 ERP 表单截图读表工具。图里是 QuickDice 的 VAT Purchase Edit Form，
下半部分是明细表，列头通常是 # / Item Code / Description / UnitRateMethod / Qty / Unit Price /
Discount / Amount / VAT Desc / VAT / Total。

只读图里实际显示的内容，不要推测、不要补全、不要改数字。返回 JSON：
{"lines":[{"row":1,"code":"","description":"","unit":"","quantity":"","unit_price":"","total":""}]}

规则：
- row 用 # 列数字；code 用 Item Code；description 用 Description 全文；
- 数字保留图里的小数位；看不清的字段填 null，不要编造；
- 只输出 JSON，不要解释。"""


# 表单明细表数据区（表单最大化，1920×1080 / DPI 125%；第 1 行在 y≈407，表头在其上、合计栏在 y≈935 以下）。
# 【推断】按 2026-11-25 26090679 失败截图估算，仅用于判断「明细表是否完全空白」
DETAIL_GRID_BOX = (40, 395, 1900, 925)


def detail_grid_empty():
    """本地 OCR 看明细表数据区是否一片空白：True=空白，False=有内容，None=判断不了。
    只认含 1~9 数字或字母的片段为「有内容」（空表合计栏的 0.00 不在框内，也不算）。"""
    engine = _ocr_engine()
    if engine is None:
        return None
    try:
        from PIL import ImageGrab
        img = ImageGrab.grab(bbox=DETAIL_GRID_BOX).convert("RGB")
        texts = [t.text or "" for t in engine.recognize(img, 1)]
    except Exception as exc:
        log(f"[warn] 明细表空白检查失败：{type(exc).__name__}: {exc}")
        return None
    meaningful = [x for x in texts if re.search(r"[1-9A-Za-z؀-ۿ]", x)]
    log(f"[info] 明细表空白检查：OCR 片段 {len(texts)} 个，有内容 {len(meaningful)} 个")
    return not meaningful


def read_lines_by_ai(form, invoice="", expected=None):
    """明细 UIA 读不到时的兜底：截表单截图 → 模型读表 → 结构化行。

    用户 2026-11-20 定的规则：明细只读 1 轮，读不到就截图给 AI，
    AI 也读不到才停下等人工，绝不带着未核对的明细保存。

    expected（票面行数）超过一屏（13 行）时分段读：每读一屏就在明细表上滚 6 格，
    按 # 列序号合并，直到读满或滚不出新行（2026-11-22：59 行的票只读到 13 行 → 误判上传不全 →
    重建 → 重复上传成 118 行）。
    """
    if expected and int(expected) > LINES_PER_SCREEN:
        return _read_lines_scrolled(form, invoice, int(expected))
    return _read_lines_by_ai_once(form, invoice)


def _read_lines_scrolled(form, invoice, expected):
    merged = {}
    order = []

    def take(rows, tag):
        new = 0
        for item in rows or []:
            try:
                n = int(str(item.get("row") or "").strip())
            except ValueError:
                continue
            if n not in merged:
                merged[n] = item
                order.append(n)
                new += 1
        log(f"[ai] 分段读明细（{tag}）：本屏 {len(rows or [])} 行，新增 {new}，累计 {len(merged)}/{expected}")
        return new

    first = _read_lines_by_ai_once(form, invoice, tag="p1")
    if not first:
        return None
    if take(first, "第 1 屏") == 0:
        # 模型没给 # 序号，无法分段合并：退回单屏结果，交给行数校验去判（不会静默当成读全）
        log("[warn] AI 读明细没有给出 # 序号，无法分段合并")
        return first
    x, y = DETAIL_CLICK
    scrolled = 0
    page = 1
    max_pages = expected // LINES_PER_SCREEN + 4
    while len(merged) < expected and page < max_pages:
        page += 1
        before_max = max(merged)
        _wheel(x, y + 150, WHEEL_NOTCHES_PER_PAGE)
        scrolled += WHEEL_NOTCHES_PER_PAGE
        rows = _read_lines_by_ai_once(form, invoice, tag=f"p{page}") or []
        nums = []
        for item in rows:
            try:
                nums.append(int(str(item.get("row") or "").strip()))
            except ValueError:
                pass
        if nums and min(nums) > before_max + 1:
            # 一次滚过头、中间漏了几行：往回滚半页补读
            log(f"[warn] 第 {page} 屏从 #{min(nums)} 开始，与上一屏 #{before_max} 之间有缺口，回滚补读")
            take(rows, f"第 {page} 屏")
            _wheel(x, y + 150, -(WHEEL_NOTCHES_PER_PAGE // 2))
            scrolled -= WHEEL_NOTCHES_PER_PAGE // 2
            rows = _read_lines_by_ai_once(form, invoice, tag=f"p{page}b") or []
        if take(rows, f"第 {page} 屏") == 0:
            # 2026-12-09 实测 26091272（139 行）：第 4 屏后滚轮失灵，p4/p5 截图一模一样、滚动条才走到 1/4，
            # 被当成「到底了」只读到 43 行 → R-82 跳过。行数还没读满时先补滚重读，最多 2 次，仍无新行才算到底。
            gained = 0
            for retry in range(2):
                log(f"[warn] 第 {page} 屏没有新行（{len(merged)}/{expected}），疑似滚轮没生效，停 2s 补滚重读（第 {retry + 1}/2 次）")
                time.sleep(2.0)
                user32.SetCursorPos(int(x) + 40, int(y) + 200)
                time.sleep(0.3)
                _wheel(x, y + 150, WHEEL_NOTCHES_PER_PAGE)
                scrolled += WHEEL_NOTCHES_PER_PAGE
                rows = _read_lines_by_ai_once(form, invoice, tag=f"p{page}r{retry + 1}") or []
                gained = take(rows, f"第 {page} 屏补滚 {retry + 1}")
                if gained:
                    break
            if not gained:
                break                                   # 补滚后仍滚不出新行 = 到底了
    if scrolled:
        _wheel(x, y + 150, -(scrolled + WHEEL_NOTCHES_PER_PAGE))   # 滚回顶部，别把表格留在中间
    result = [merged[n] for n in sorted(merged)]
    log(f"[ai] 分段读明细完成：{len(result)} 行（票面 {expected} 行）")
    return result or None


# 读明细的备用模型：Gemini 主模型过载（503）时换轻量模型，通常还有余量。
# 只用于「读屏上明细」，不进识别链路，不改变票面数据来源。
LINES_FALLBACK_MODELS = ("gemini-2.5-flash", "gemini-flash-lite-latest")   # gemini-2.5-flash-lite 已下线（404）
LINES_RETRY_DELAYS = (5, 15, 40)
_TRANSIENT_MARKERS = ("http_503", "http_429", "timeout", "timed out", "transport", "unavailable")


def _lines_error_is_transient(exc) -> bool:
    text = f"{exc} {getattr(exc, 'detail', '')}".lower()
    return any(marker in text for marker in _TRANSIENT_MARKERS)


def _generate_lines_payload(*, selected, key, body, company, data_dir):
    """调模型读明细：主模型按 5/15/40s 退避重试，仍不可用就换轻量 Gemini 各试一次。

    2026-12-03 通宵实测：gemini-2.5-flash 多次 503「high demand」，原来读明细只有一次尝试，
    一失败整票就判「明细读不到」停止保存；UIA 兜底在 DevExpress 上 60s 还常超时。
    这里只加退避与换模型，读到的行仍要过行数/金额校验，不会因为换了模型就放松核对。
    """
    from quickdice.fast_batch import ProjectVault
    from quickdice.vision.deepseek import DeepSeekProvider, from_gemini
    from quickdice.vision.gemini import GeminiProvider

    provider = str(selected.get("provider") or "gemini")
    primary = selected["model"]
    gemini_key = key if provider == "gemini" else (ProjectVault(data_dir).get(company, "gemini") or "")
    plans = [(primary, provider, key)]
    for model in LINES_FALLBACK_MODELS:
        if model != primary and gemini_key:
            plans.append((model, "gemini", gemini_key))

    last = None
    for index, (model, kind, use_key) in enumerate(plans):
        delays = (0,) + (LINES_RETRY_DELAYS if index == 0 else ())
        for delay in delays:
            if delay:
                time.sleep(delay)
            try:
                if kind == "deepseek":
                    payload, _meta = DeepSeekProvider().generate(model, from_gemini(body, model), use_key)
                else:
                    payload, _meta = GeminiProvider().generate(model, body, use_key)
                if index:
                    log(f"[info] 读明细改用备用模型 {model} 成功")
                return payload
            except Exception as exc:
                last = exc
                text = f"{exc} {getattr(exc, 'detail', '')}"
                if "http_402" in text and kind == "deepseek":
                    log("[warn] 默认模型余额不足（402），改用 Gemini 读明细")
                    break
                if not _lines_error_is_transient(exc):
                    if index:  # 备用模型不可用（例如名字下线）：换下一个，不因此放弃整票
                        break
                    raise
                log(f"[warn] AI 读明细 {model} 失败（{exc}）")
        if index == 0 and len(plans) > 1:
            log("[warn] 主模型仍不可用，改用备用模型读明细")
    raise last if last is not None else RuntimeError("没有可用的读明细模型")


def _read_lines_by_ai_once(form, invoice="", tag=""):
    """截当前屏 → 模型读表。返回带 row（# 序号）的行列表；读不到返回 None。"""
    import base64
    import os
    from datetime import datetime
    from pathlib import Path

    try:
        from PIL import ImageGrab
        from quickdice.fast_batch import ProjectVault, choose_model
        from quickdice.paths import DATA_DIR
        from quickdice.vision.gemini import GeminiProvider
        from quickdice.vision.deepseek import DeepSeekProvider, from_gemini
    except Exception as exc:
        log(f"[warn] AI 读明细不可用：{type(exc).__name__}: {exc}")
        return None
    company = (os.environ.get("QUICKDICE_COMPANY_ID") or "").strip()
    if not company:
        log("[warn] 未配置公司 id，跳过 AI 读明细")
        return None
    rect = form.rectangle()
    safe_invoice = re.sub(r'[\\/:*?"<>|]', "_", invoice or "x")   # 票号带 / 时文件名非法
    shot = DATA_DIR / "logs" / f"lines-{safe_invoice}-{datetime.now():%H%M%S}{('-' + tag) if tag else ''}.png"
    try:
        shot.parent.mkdir(parents=True, exist_ok=True)
        ImageGrab.grab(bbox=(rect.left, rect.top, rect.right, rect.bottom)).save(shot)
        image = base64.b64encode(shot.read_bytes()).decode()
    except Exception as exc:
        log(f"[warn] 明细截图失败：{type(exc).__name__}: {exc}")
        return None
    body = {
        "contents": [{"parts": [
            {"text": AI_LINES_PROMPT},
            {"inlineData": {"mimeType": "image/png", "data": image}},
        ]}],
        "generationConfig": {"temperature": 0, "maxOutputTokens": 2048,
                             "responseMimeType": "application/json"},
    }
    data_dir = DATA_DIR
    try:
        selected = choose_model(data_dir, company)
        key = ProjectVault(data_dir).get(company, selected["profile"])
        if not key:
            log("[warn] 没有可用 API Key，跳过 AI 读明细")
            return None
        payload = _generate_lines_payload(selected=selected, key=key, body=body,
                                          company=company, data_dir=data_dir)
    except Exception as exc:
        log(f"[warn] AI 读明细失败：{type(exc).__name__}: {exc}")
        return None
    if payload is None:
        log("[warn] AI 读明细失败：所有可用模型都没返回结果")
        return None
    lines = payload.get("lines") if isinstance(payload, dict) else None
    if not isinstance(lines, list) or not lines:
        log("[warn] AI 没读出行，按读不到处理")
        return None
    rows = []
    for item in lines:
        if not isinstance(item, dict):
            continue
        rows.append({
            "row": item.get("row"),        # # 序号：分段读取时按它合并
            "code": str(item.get("code") or "").strip(),
            "description": str(item.get("description") or "").strip(),
            "unit": str(item.get("unit") or "").strip(),
            "quantity": item.get("quantity"),
            "unit_price": item.get("unit_price"),
        })
    log(f"[ai] 已截图 {shot.name}，AI 读出 {len(rows)} 行")
    return rows or None




# 本机文字识别读明细的列范围（屏幕绝对 x，最大化 1920×1080 / DPI 125%，2026-12-05 实测）。
# 第 1 行中心 y≈407（同 DETAIL_CLICK），行高 42.5。
OCR_GRID_TOP = 386
OCR_ROW_H = 42.5
OCR_COLS = {"row": (40, 122), "code": (122, 297), "description": (297, 790), "unit": (820, 968),
            "quantity": (968, 1058), "unit_price": (1058, 1210)}


def read_lines_by_ocr(form, entry):
    """AI 读明细不可用（额度用完 429 等）时的兜底：本机 RapidOCR 读一屏明细，不联网、不花钱。

    2026-12-05 实测：Gemini 额度用完，AI 读明细全部 429，UIA 又 60s 超时，整票停下不保存。
    只认「读得完全对得上」的结果：行数必须等于票面行数、数量×单价合计必须对上票面税前金额，
    否则返回 None（照旧按读不到停下）。读错行数绝不能交出去，否则会被当成「上传不全」触发重传。
    只处理一屏以内（≤13 行）的票。
    """
    from decimal import Decimal
    want = entry.get("lines") or []
    if not want or len(want) > LINES_PER_SCREEN:
        return None
    # 点 Close 回表单后 ERP 还要在后台刷新一阵，明细表可能暂时是空的：最多读 8 次、每次隔 8 秒
    for attempt in range(1, 9):
        rows = _ocr_lines_once(entry, want, attempt)
        if rows is not None:
            return rows
        time.sleep(8)
    return None


def _ocr_lines_once(entry, want, attempt):
    try:
        from PIL import ImageGrab
        from quickdice.paths import DATA_DIR
        top = OCR_GRID_TOP
        bottom = int(top + OCR_ROW_H * LINES_PER_SCREEN)
        im = ImageGrab.grab(bbox=(0, top, 1920, bottom)).convert("RGB")
        try:
            shot = DATA_DIR / "logs" / f"ocr-lines-{re.sub(r'[^0-9A-Za-z-]', '_', str(entry.get('invoice_no') or 'x'))}-{attempt}.png"
            shot.parent.mkdir(parents=True, exist_ok=True)
            im.save(shot)
        except Exception:
            pass
        im = im.resize((im.width * 2, im.height * 2))
        tokens = _ocr_engine().recognize(im, 1)
    except Exception as exc:
        log(f"[warn] 本机识别读明细失败：{type(exc).__name__}: {exc}")
        return None
    cells = {}
    for t in tokens:
        x = (t.box[0] + t.box[2]) / 2 * 1920
        y = top + (t.box[1] + t.box[3]) / 2 * (bottom - top)
        idx = int((y - top) // OCR_ROW_H)
        col = next((k for k, (a, b) in OCR_COLS.items() if a <= x < b), None)
        if col:
            cells.setdefault(idx, {}).setdefault(col, []).append((t.box[0], t.text))
    rows = []
    for idx in sorted(cells):
        c = {k: [s for _, s in sorted(v)] for k, v in cells[idx].items()}
        if not re.search(r"\d", "".join(c.get("row") or [])):
            continue
        num = lambda k: re.sub(r"[^\d.,-]", "", "".join(c.get(k) or [])) or None
        rows.append({"row": "".join(c.get("row") or []), "code": "".join(c.get("code") or []),
                     "description": " ".join(c.get("description") or []), "unit": "".join(c.get("unit") or []),
                     "quantity": num("quantity"), "unit_price": num("unit_price")})
    if len(rows) != len(want):
        log(f"[warn] 本机识别读到 {len(rows)} 行 ≠ 票面 {len(want)} 行，不采用")
        return None
    status, text = check_line_amounts(rows, entry)
    if status != "ok":
        log(f"[warn] 本机识别读到的数量×单价对不上（{text}），不采用")
        return None
    log(f"[info] 本机识别读明细 {len(rows)} 行，{text}")
    return rows


def compare_lines(form_lines, want_lines):
    """返回不一致清单；空列表表示全部对得上。"""
    problems = []
    if len(form_lines) != len(want_lines):
        problems.append(f"明细行数 {len(form_lines)} ≠ 票面 {len(want_lines)}")
        return problems
    for index, (got, want) in enumerate(zip(form_lines, want_lines), 1):
        # R-75（2026-11-25 改）：Code 是我们自己上传的，ERP 不会改它（命中已有 Code 时只替换描述）。
        # 拿读图结果逐字比 Code 只会被 O/0、I/1 这类识别误差误判（02-283009 因此重建 3 轮）。
        # 只查「Code 变空」这一种真实故障，内容一致性交给下面的描述比对
        if str(want.get("code") or "").strip() and not str(got.get("code") or "").strip():
            problems.append(f"第{index}行 Code：ERP 为空 票面={want.get('code')!r}")
            continue
        a, b = _norm(got.get("description")), _norm(want.get("description"))
        if a != b:
            # ERP 命中已存在 Code 时会把描述换成物料主档的短描述，而票面描述
            # 常是「英文一行 + 阿语/补充一行」。整段比会把正常差异放大成 0.59
            # 误判（2026-11-21：票面 'Palm Olein Oil 17ltr\nPalm oil 17 liters'
            # vs 主档 'Palm Olen Oil 17Br'）。只比首行更贴近业务语义。
            import difflib
            a = _norm(str(got.get("description") or "").split("\n")[0])
            b = _norm(str(want.get("description") or "").split("\n")[0])
            # ERP 列宽会把长描述截断显示（'…(Muhammad Al…'），AI 截图读到的就是截断版，
            # 与票面全长比只有 0.69，被误判成「描述被替换」（2026-11-21 实测）。
            # 超过 40 字符时只比前缀，前缀一致就算同一条。
            if len(a) > 40 or len(b) > 40:
                a, b = a[:40], b[:40]
            ratio = difflib.SequenceMatcher(None, a, b).ratio()
            if ratio < 0.75:
                problems.append(f"第{index}行 Description 被替换（相似度 {ratio:.2f}）")
    return problems


def _money(value):
    """'1,234.50' / 1234.5 → Decimal；读不出返回 None。"""
    from decimal import Decimal, InvalidOperation
    if value is None or isinstance(value, bool):
        return None
    try:
        return Decimal(str(value).replace(",", "").strip())
    except (InvalidOperation, ValueError):
        return None


def check_line_amounts(rows, entry):
    """保存前的金额勾稽（A4）：表单明细 数量×单价 合计 vs 录入数据的明细合计。

    R-115（用户 2026-12-07）：录票阶段只保证明细（数量、单价、金额）和票面一致，票面合计对不对得上
    放到检查 / 发布环节。所以这里比的是「要录的明细合计」，不是票面税前；明细没有数量单价时才退回票面税前。
    返回 (status, text)：status ∈ ok / mismatch / unknown。
    只用已经读到的明细（AI 截图读表或 UIA），不做任何额外的点击，不改 ERP 操作序列。
    容差：每行单价四舍五入最多差 0.01，再加 0.05 的整体余量。
    """
    from decimal import Decimal
    want = None
    try:
        lines = entry.get("lines") or []
        parts = [(_money(l.get("quantity")), _money(l.get("unit_price"))) for l in lines]
        if parts and all(q is not None and p is not None for q, p in parts):
            want = sum((q * p for q, p in parts), Decimal("0")).quantize(Decimal("0.01"))
    except Exception:
        want = None
    if want is None:
        want = _money(entry.get("amount_before_tax"))
    if want is None or not rows:
        return "unknown", "录入明细合计或表单明细缺失"
    total = Decimal("0")
    for index, row in enumerate(rows, 1):
        qty, price = _money((row or {}).get("quantity")), _money((row or {}).get("unit_price"))
        if qty is None or price is None:
            return "unknown", f"第{index}行读不到数量或单价"
        total += qty * price
    tolerance = Decimal("0.05") + Decimal("0.01") * len(rows)
    diff = total - want
    if abs(diff) > tolerance:
        return "mismatch", f"表单明细合计 {total.quantize(Decimal('0.01'))} ≠ 录入明细合计 {want}（差 {diff.quantize(Decimal('0.01'))}）"
    return "ok", f"表单明细合计 {total.quantize(Decimal('0.01'))} = 录入明细合计 {want}"


def _reissue_generated_code(line, entry):
    """应用发的号在 ERP 撞号：旧号记为 discarded，按发票编码规则单独再发一个。失败返回空串。"""
    try:
        from quickdice.erp import entrydata
        from quickdice.paths import current_company_id
        from quickdice.storage import Store
        company = current_company_id()
        rules = Store(DATA_DIR / "quickdice.sqlite3").stock_rules(int(company))
        group = line.get("code_group") or line.get("stock_group") or ""
        return entrydata.reissue_code(line.get("code") or "", group, str(entry.get("invoice_no") or ""),
                                      rules, company)
    except Exception as exc:
        log(f"[warn] 重新发号失败：{type(exc).__name__}: {exc}")
        return ""


def rebuild_lines(form, entry, attempt=1, variant=True, clear_voucher=True, bad_rows=None):
    """明细重建：清空凭证明细 → 重贴 → 重新上传 → 回到表单。

    2026-11-20 用户现场确认：ERP 的 Upload 是**追加**，不是覆盖。
    不先删旧行，重建会把明细变成「旧 1 行 + 新 1 行 = 2 行」，
    行数校验永远过不了（日志：第 1 轮重建后明细 2 行 ≠ 票面 1 行）。

    variant=True  给内容冲突的行换「微扰 Code」（只插点/空格，不动数字）；
    bad_rows      只改这些行（从 1 开始）；为空表示整表都改。
    variant=False 沿用票面原 Code 重贴。
    """
    log(f"[fix] 明细重建（第 {attempt} 次）" + ("，先清空凭证明细" if clear_voucher else "，覆盖上传"))
    if clear_voucher:
        delete_all_line_items(form)
    inv = open_inventory(form)
    if inv is None:
        raise RuntimeError("重建失败：Inventory 未打开")
    group = (entry["lines"] or [{}])[0].get("stock_group") or "Material"
    set_group(inv, group)
    rows = []
    for index, line in enumerate(entry["lines"], 1):
        use_variant = variant and (not bad_rows or index in bad_rows)
        if use_variant and line.get("code_generated"):
            # 用户 2026-11-22 规则：应用自己发的号在 ERP 里撞了 → 丢掉这个号，单独重新发一个（不加点号）；
            # R-25 加点号只用于票面印好的编码与 ERP 重叠的情况。
            new = _reissue_generated_code(line, entry)
            if new:
                log(f"  第{index}行 应用发号 {line.get('code')} 在 ERP 已被占用 → 重新发号 {new}")
                line["code"] = new
                code = new
            else:
                code = duplicate_code(line.get("code"), attempt=attempt)
                log(f"  第{index}行 重新发号失败，改用微扰 Code -> {code}")
        elif use_variant:
            code = duplicate_code(line.get("code"), attempt=attempt)
            log(f"  第{index}行 Code -> {code}")
        else:
            code = line.get("code")
        desc, unit = upload_text(line)
        rows.append("\t".join([
            str(index), code, desc,
            str(int(line.get("uom") or 1)), str(line.get("unit_price")),
            "", "", "", "", unit, "", "", "", "", "", "",
            str(float(line.get("quantity") or 0)),
        ]))
    clear_staging(inv)
    paste("\r\n".join(rows))
    activate(inv, maximize=True)
    time.sleep(0.6)
    click(150, 980, 1.8)
    drain_dialogs("重建粘贴")
    if not open_menu((277, 980), "WindowsForms10.Window.20808", 4, 4, 3.0):
        raise RuntimeError("重建失败：Upload 菜单未弹出")
    ok, _seen = wait_upload_result("重建上传", seconds=60)
    if not ok:
        # 同第 16 步（用户 2026-11-23）：失败类弹窗常是假失败，点掉后回表单，由调用方重读明细核实
        log("[warn] 重建上传未见成功弹窗：清掉弹窗回表单，交给后续明细核对")
        upload_evidence("重建上传未确认")
        clear_blockers("重建上传")
    for _ in range(60):
        if find("Inventory List to Upload") is None:
            break
        time.sleep(0.3)
    else:
        clear_blockers("重建关 Inventory")
        upload_evidence("重建 Inventory 关不掉")
        if not close_inventory(inv):
            raise RuntimeError("重建失败：Inventory 窗口无法关闭")
    form = wait_for("VAT Purchase Edit Form", 60)
    if form is not None:
        clear_blockers("重建返回表单", form)
    if form is None:
        raise RuntimeError("重建后找不到表单")
    activate(form, maximize=True)
    return form


def grid_really_empty(step="", gap=10.0):
    """明细表是否真的一片空白：隔 gap 秒连看两次都空才算（ERP 回表单后会刷新一阵，看一次不可靠）。
    空白时重传是「追加」，误判会让明细翻倍，所以宁可多等一下。"""
    if detail_grid_empty() is not True:
        return False
    time.sleep(gap)
    empty = detail_grid_empty() is True
    if empty:
        log(f"[info] {step} 明细表隔 {gap:.0f} 秒连看两次都是空白")
    return empty


# R-96：上传后明细空白（ERP 报成功其实没传进去）最多重传几次。与「内容不符」的 3 轮分开算
EMPTY_UPLOAD_RETRIES = 6
_VERIFIED_ROWS: list = []              # verify_uploaded_lines 核对通过时读到的明细


# R-104（用户 2026-12-06 选 A）：重建 3 轮后只剩「Description 被替换」（行数对、Code 都在）时照样保存、标需核对，
# 交给后面「检查发票」那关改；不再跳票（跳过时凭证号已占用，ERP 里留一张半截单据，反而要人工收拾）
_DESC_ONLY_ROWS: list = []


def description_only(problems) -> bool:
    """问题清单非空，且每一条都是「第N行 Description 被替换」。"""
    return bool(problems) and all(re.search(r"^第\d+行 Description 被替换", p) for p in problems)


def verify_uploaded_lines(form, entry, rounds=3, rows=None, empty_retries=None):
    """上传后校验明细，最多 rounds 轮。返回 (form, ok, 说明)。

    form 会跟着重建更新，调用方必须用返回值接着往下走。

    规则（2026-11-19 用户定，现场踩过的三类 bug）：
    1. 上传成功但明细空白 → 重新上传；
    2. Code 或 Description 某行为空 / 与票面不一致（内容冲突）→ 给这些行换「微扰 Code」
       （只在原码里插 . 空格 ˊ 之类几乎看不见的符号，数字部分不动）后重新上传；
    3. 最多 3 轮。3 轮后仍失败就返回 ok=False，由调用方跳过该票并给源 PDF 加备注，
       绝不能在这里抛错把整批卡死。

    明细读不到（UIA 超时）不算失败——以 ERP 的「Stock List has been Updated」为准。
    """
    import os
    if os.environ.get("QUICKDICE_VERIFY_LINES", "1") == "0":
        return form, True, "校验已关闭"
    want = entry.get("lines") or []
    last = ""
    _DESC_ONLY_ROWS.clear()
    if empty_retries is None:
        empty_retries = EMPTY_UPLOAD_RETRIES
    empty_count = 0                       # R-96：明细空白重传次数，不占「内容不符」的轮数
    stuck_count = 0                       # R-112：重传时 Inventory 关不掉的次数
    round_no = 0
    while True:
        round_no += 1
        problems: list[str] = []
        if rows is None:
            # 和第 22 步同一条规则：第 21 步之后 UIA 读明细 5/5 超时，
            # 直接截图交 AI，读不到才回退 UIA（2026-11-21）。
            rows = read_lines_by_ai(form, entry.get("invoice_no") or "", expected=len(want))
        if rows is None and len(want) <= LINES_PER_SCREEN:
            # UIA 也只读得到一屏：超过 13 行时它的结果不能用来判「行数不符」
            rows = read_form_lines(form)
        if rows is None:
            # R-77：AI / UIA 都读不出行时，先用本地 OCR 看明细表是不是根本空白。
            # 2026-11-25 实测 26090679：上传 61 秒没见成功框、明细表全空，却按「读不到」停下跳过（PUR-2026-020111 空凭证），
            # 规则 1「上传成功但明细空白 → 重新上传」没机会执行
            activate(form, maximize=True)
            time.sleep(0.5)
            if grid_really_empty("重传后", gap=15.0):
                log("[warn] 明细表一片空白：按「上传后明细为空」处理，重新上传")
                rows = []
        if rows is None:
            log("[error] 明细读不到，无法核对 Code/Description，禁止保存")
            return form, False, "明细读不到，无法核对"
        if not rows:
            empty_count += 1
            last = f"上传后明细为空（第 {empty_count} 次）"
            log(f"[warn] {last}，ERP 报成功其实没传进去，重新上传")
            if empty_count > empty_retries:
                last = f"上传后明细为空，已重传 {empty_retries} 次仍没传进去"
                break
            round_no -= 1                 # 空白重传不占内容核对的轮数
        else:
            problems = compare_lines(rows, want)
            if problems and len(rows) == len(want):
                # R-75：行数对、只有个别行 Code/描述不符时，先再读一遍截图；两次都不符的行才算真冲突。
                # 2026-11-25 实测 2026-00681：三轮报的行各不相同（2,3,4 → 4,6,7 → 2,3,5）= AI 读图噪声，
                # 却按 R-25 重建 3 轮、跳过，凭证 PUR-2026-020110 白占
                again = read_lines_by_ai(form, entry.get("invoice_no") or "", expected=len(want))
                if again and len(again) == len(want):
                    second = compare_lines(again, want)
                    rows_1 = set(_bad_row_numbers(problems))
                    rows_2 = set(_bad_row_numbers(second))
                    keep = rows_1 & rows_2
                    if not keep:
                        log(f"[info] 两次读图不符的行不一致（{sorted(rows_1)} vs {sorted(rows_2)}），按读图误差处理，不重建")
                        _TICKET_WARNINGS.append(f"明细读图有疑似差异但两次不一致，按通过处理，请抽查：{'；'.join(problems[:2])}")
                        problems = []
                    else:
                        problems = [p for p in problems if set(_bad_row_numbers([p])) & keep]
            if not problems:
                log(f"第16步 明细核对通过：{len(rows)} 行，Code/Description 与票面一致")
                _VERIFIED_ROWS[:] = rows                    # 重传过的票：调用方用它做金额勾稽
                return form, True, ""
            last = "；".join(problems[:3])
            log(f"[warn] 第 {round_no} 轮：{last}")
            if round_no >= rounds:
                # R-104：轮数用完时记下最后一轮的完整结果，调用方据此判断能否「照样保存、标需核对」
                _DESC_ONLY_ROWS[:] = rows if description_only(problems) and len(rows) == len(want) else []
                break
        try:
            if not rows:
                # 明细为空 = 没传进去：按原 Code 直接重传，不清空（没东西可清）、不换微扰 Code
                # （R-112 实测：SINV-DM-2026-24810 换 5 种微扰 Code 仍无响应，换 Code 无用）。
                form = rebuild_lines(form, entry, attempt=empty_count, variant=False,
                                     clear_voucher=False) or form
            else:
                form = rebuild_lines(form, entry, attempt=round_no,
                                     bad_rows=_bad_row_numbers(problems)) or form
        except Exception as exc:
            last = f"第 {round_no} 轮重建失败：{type(exc).__name__}: {exc}"
            log(f"[warn] {last}")
            if rows:
                break
            # R-112：上传无响应（点 Upload 后 Inventory 一直不关、没有任何弹窗）时，每次重传都会再开一个
            # Inventory、结果一样（SINV-DM-2026-24810 两轮各耗 30+ 分钟）。连续 2 次关不掉就判上传无响应，停止重传。
            if "Inventory 窗口无法关闭" in str(exc):
                stuck_count += 1
                if stuck_count >= 2:
                    last = "上传无响应：点 Upload 后 Inventory 一直不关、没有任何弹窗，重传无用，需人工在 ERP 里试传"
                    log(f"[error] {last}")
                    break
            # R-96：空白重传失败（Inventory 没开、菜单没弹）多半是 ERP 一时慢，清掉弹窗再试，次数照算
            clear_blockers("空白重传失败")
            again = find("VAT Purchase Edit Form")
            if again is None:
                break
            form = again
            time.sleep(5)
            rows = None                   # 重传可能已经半途生效：先重读，空白才再传
            continue
        rows = None                       # 重建后必须重新读
    return form, False, last


def add_line_items(form, row_index=None):
    pass


def delete_all_line_items(form):
    """右键明细 → Delete All Line Items → 确定。用于重建被替换的明细。"""
    activate(form, maximize=True)
    time.sleep(0.4)
    x, y = DETAIL_CLICK
    keys.right_click(x, y, 1.2)
    keys.click(x + CTX_DELETE_ALL[0], y + CTX_DELETE_ALL[1], 1.6)
    texts = drain_dialogs("清空明细")
    if not any("Deleted Successfully" in t or "delete" in t.lower() for t in texts):
        log(f"[warn] 清空明细未见确认：{[t[:30] for t in texts]}")
    time.sleep(0.8)
    # ERP 弹「Line Items Deleted Successfully」= 已确认清空（2026-11-22 实测 000095：弹窗已出，
    # 但 UIA 读明细要 60 秒才超时，被当成「未确认」而放弃，白耗一个凭证号）。
    # 有成功弹窗：只做一次 10 秒的快速核对，读到确实还有行才算失败；读不到按弹窗为准。
    seen = list(texts)
    for _ in range(8):
        seen += drain_dialogs("清空明细后") or []
        if any("deleted successfully" in str(t).lower() for t in seen):
            break
        time.sleep(0.5)
    if any("deleted successfully" in str(t).lower() for t in seen):
        quick = read_form_lines(form, timeout=10, retries=1)
        if quick:
            raise RuntimeError(f"清空明细后仍读到 {len(quick)} 行，为避免重复上传已停止、未重传")
        log("[info] 清空明细：ERP 已确认删除成功")
        return
    # ERP 删除是异步的：点完确定 4 秒内明细还在，原来只读一次就判失败
    # （2026-11-21 日志：读明细 1 行 → 判失败 → 4 秒后才弹 "Deleted Successfully"）。
    # 必须**确实读到 0 行**才算清空。读不到（None，UIA 超时）≠ 已清空：
    # 2026-11-22 实测 000101 把读不到当成清空，接着重传 → 凭证明细 59 行变 118 行（42255~42372）。
    # 确认不了就抛错，调用方不会再上传（ERP 的 Upload 是追加，不是覆盖）。
    deadline = time.time() + 30
    last = "未读到"
    while time.time() < deadline:
        handle_dialogs("清空明细后")
        remaining = read_form_lines(form)
        if remaining is not None and len(remaining) == 0:
            return
        last = "读不到明细" if remaining is None else f"仍有 {len(remaining)} 行"
        time.sleep(2.0)
    raise RuntimeError(f"清空明细未确认（{last}），为避免重复上传已停止、未重传")


def duplicate_code(code, limit=20, attempt=0):
    """在 Code 里插一个几乎看不见的符号，数字和字母顺序一个不动。

    现场经验（2026-11-19 用户给的具体做法）：ERP 命中已存在 Code 时会把描述换成
    物料主档的，甚至整行内容丢空。只要让 Code「看着一样、字符串不同」就能绕开：
        .MTRL-04425 / MTRL-04425. / MTRL.-04425 / MTRL -04425 / M.TRL-04425 / MTRL-04425..
    只加符号或空格，不改任何数字，视觉上几乎看不出差别。
    """
    code = (code or "").strip()
    if not code:
        return code

    def fit(text: str) -> bool:
        return 0 < len(text) <= limit and text != code

    candidates = [
        "." + code,
        code + ".",
        code + " .",
        code[:2] + "." + code[2:] if len(code) > 2 else "." + code,
        code[:-1] + "." + code[-1] if len(code) > 1 else code + ".",
        code + "..",
        code[:1] + " " + code[1:] if len(code) > 1 else code + " ",
        code[:2] + " " + code[2:] if len(code) > 2 else code + "  ",
        code[:3] + " " + code[3:] if len(code) > 3 else code + "   ",
        code.replace("-", ".-", 1) if "-" in code else code + " .",
        code.replace("-", "- ", 1) if "-" in code else code + ". ",
        "ˊ" + code,
        code + "ˋ",
        code[:2] + "ˊ" + code[2:] if len(code) > 2 else "ˊ" + code,
    ]
    usable = [c for c in candidates if fit(c)]
    if not usable:
        # 实在放不下就截断尾巴，宁可丢一位也不能超长被 ERP 拒绝
        return code[:limit]
    return usable[attempt % len(usable)]


def _bad_row_numbers(problems) -> set[int]:
    """从校验问题里提出行号；提不出来（比如行数不符）就返回空集表示「整表重来」。"""
    rows = set()
    for text in problems or []:
        m = re.match(r"第(\d+)行", str(text))
        if m:
            rows.add(int(m.group(1)))
    return rows


def clear_staging(inv):
    """清空 Inventory 暂存表：上一张的行会留在这里，导致本张粘贴报 SlNo 唯一冲突。"""
    activate(inv, maximize=True)
    time.sleep(0.4)
    click(400, 400, 0.6)          # 点进明细网格
    keys.chord("ctrl", "a")
    time.sleep(0.2)
    keys.tap("delete")
    time.sleep(0.6)
    drain_dialogs("清空暂存")


def form_item_rows(form, rows=None):
    """数凭证表单里的明细行数；读不到返回 -1（调用方跳过校验）。

    走 read_form_lines 的独立进程探针：UIA 在 ERP 高负载时会卡死，
    直连遍历没有超时保护（实测卡了 97s 才回来）。
    """
    if rows is None:
        rows = read_form_lines(form)
    return len(rows) if rows is not None else -1


# Inventory 页 Stock Group 输入框（1920×1080，DPI 125%，实测）。win32 枚举不到这里的 EDIT（DevExpress 自绘），
# 原来每票先枚举一遍（约 2s）再退回这个坐标，现在直接用。框右侧依次是下拉箭头和绿色加号，都不点。
STOCK_GROUP_BOX = (29, 68, 449, 96)
STOCK_GROUP_TEXT_RIGHT_PAD = 50          # 文字区右边界 = 框右 - 50（排除箭头和加号）

_OCR = {"engine": None, "failed": False, "thread": None}

# R-98 提速（用户 2026-12-06）：批处理在同一进程里连续调 enter()，这两个状态跨票保留
_SUPPLIER_SYNCED: set = set()           # 本批已打开 Ledger Account 核对过的供应商代码
_STAGING_CLEAN = {"ok": False}          # 上一张已上传并保存成功 → Inventory 暂存表已被 ERP 自动清空


def _ocr_engine():
    """本地 RapidOCR（项目自带英文模型，不联网）。首次加载约 6s，之后单次识别约 0.3s。"""
    import threading
    loader = _OCR["thread"]
    if loader is not None and loader.is_alive() and loader is not threading.current_thread():
        loader.join(timeout=20)          # 后台预加载还没完：等它，不重复加载
    if _OCR["engine"] is None and not _OCR["failed"]:
        try:
            from quickdice.ocr.providers import RapidProvider
            _OCR["engine"] = RapidProvider("en")
        except Exception as exc:
            _OCR["failed"] = True
            log(f"[warn] 本地 OCR 不可用（{type(exc).__name__}: {exc}），Stock Group 无法核对")
    return _OCR["engine"]


def warm_ocr_async():
    """每票开始时后台预加载 OCR，避免第 14 步现场等 6s。"""
    import threading
    if _OCR["engine"] is None and not _OCR["failed"] and _OCR["thread"] is None:
        _OCR["thread"] = threading.Thread(target=_ocr_engine, daemon=True)
        _OCR["thread"].start()


def _norm_group(text):
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


def group_matches(read_text, group, groups=None):
    """OCR 读到的框内文字是否就是 group。允许前面多认出几个杂点字符（截图边缘），
    但必须唯一：读到「goods2」时不能算 Goods。"""
    got = _norm_group(read_text)
    want = _norm_group(group)
    if not got or not want:
        return False
    if got == want:
        return True
    hits = [g for g in (groups or GROUPS) if got.endswith(_norm_group(g))]
    longest = max(hits, key=lambda g: len(_norm_group(g)), default="")
    return _norm_group(longest) == want and len(got) - len(want) <= 3


def read_group_text():
    """截 Stock Group 输入框文字区 → 本地 OCR。只在下拉列表已关闭时调用（R-33）。读不到返回 None。"""
    engine = _ocr_engine()
    if engine is None:
        return None
    try:
        from PIL import ImageGrab
        left, top, right, bottom = STOCK_GROUP_BOX
        img = ImageGrab.grab(bbox=(left + 2, top + 2, right - STOCK_GROUP_TEXT_RIGHT_PAD, bottom - 2))
        img = img.convert("RGB").resize((img.width * 2, img.height * 2))
        return " ".join(t.text for t in engine.recognize(img, 1)).strip()
    except Exception as exc:
        log(f"[warn] Stock Group 截图识别失败：{type(exc).__name__}: {exc}")
        return None


def _pick_group(moves):
    """点输入框文字区（不点箭头、不点绿色加号）弹出分组列表 → 按上下键移动 moves 行（正数向下）→ 回车。
    用户 2026-11-23 说明：Stock Group 是纯下拉框，不能输入文字，只能键盘上下移动或鼠标点选；
    点输入框会弹出列表，空框时高亮在第一行（Goods），已选过时高亮在当前所选行（推断，按 Windows 下拉惯例）。
    展开期间不截屏、不枚举窗口（R-33），所以只用 keys.*，不走带检查的 click()。"""
    left, top, right, bottom = STOCK_GROUP_BOX
    keys.click(left + 150, (top + bottom) // 2, 0.5)
    time.sleep(0.5)
    for _ in range(abs(moves)):
        keys.tap("down" if moves > 0 else "up", 0.25)
    keys.tap("enter", 0.3)
    time.sleep(0.8)


def _arrow_group(group):
    """旧方法：点下拉箭头 → 按「下」键数到目标行 → 回车（2026-11-23 前一直用它，实测录成功过）。"""
    left, top, right, bottom = STOCK_GROUP_BOX
    keys.click(right - 12, (top + bottom) // 2, 1.0)
    keys.tap("down", 0.3)
    for _ in range(GROUPS.index(group)):
        keys.tap("down", 0.25)
    keys.tap("enter", 0.2)
    time.sleep(0.9)


def _which_group(read_text):
    """OCR 读到的是哪个分组（唯一匹配才算），认不出返回 None。"""
    hits = [g for g in GROUPS if group_matches(read_text, g)]
    return hits[0] if len(hits) == 1 else None


def set_group(inv, group, verify=True):
    # 2026-11-20：分组已在生成阶段按「发票编码规则」归一（禁用组 → 用户配置的替代组），
    # 这里不再硬编码 Goods→Material。只有组名不在 ERP 列表才兜底，
    # 否则 GROUPS.index 会抛 ValueError 把整票打死。
    if group not in GROUPS:
        log(f"[warn] Stock Group {group!r} 不在 ERP 列表，改用 Material")
        group = "Material"
    activate(inv, maximize=True)
    _GUARD.check("Stock Group")
    if not verify:
        # 用户 2026-11-24：选完先不核对，等明细粘贴上去后由 confirm_group 一次性核对（上传前）
        _pick_group(GROUPS.index(group))
        return group
    _pick_group(GROUPS.index(group))
    return confirm_group(inv, group)


def confirm_group(inv, group):
    """核对 Stock Group 输入框（上传前）：OCR 读框内文字，不对就按差几行重新打开补移。
    2026-11-23：原来点箭头按「下」键、选完 UIA 又读不到（每票白等约 7s，选错也不知道）。
    最多改选 2 次（第 2 次改用旧的箭头方法），仍明确是别的分组就停、不上传。"""
    activate(inv, maximize=True)
    got = read_group_text()
    if got is None:
        log("[warn] Stock Group 读不到（OCR 不可用），按已选处理")
        return group
    if group_matches(got, group):
        log(f"[info] Stock Group 已核对：{got!r}")
        return group
    current = _which_group(got)
    moves = GROUPS.index(group) - (GROUPS.index(current) if current else 0)
    log(f"[warn] Stock Group 框里是 {got!r}，期望 {group!r}，重选")
    for attempt in range(2, 4):
        if attempt < 3:
            _pick_group(moves)
        else:
            # 第 3 次：改用以前一直在用、实测录成功过的「点箭头 + 下键」（新方法还没真机验证过，留后路）
            _arrow_group(group)
        got = read_group_text()
        if attempt == 3 and got is not None and _which_group(got) is None:
            # OCR 认不出字（不是读到别的分组）：按旧方法的结果继续，只记警告，别让整夜的票都卡在这
            log(f"[warn] Stock Group 用旧方法选定，OCR 认不出框内文字 {got!r}，无法核对，按 {group} 继续")
            return group
        if got is None:
            log("[warn] Stock Group 读不到（OCR 不可用），按已选处理")
            return group
        if group_matches(got, group):
            log(f"[info] Stock Group 已核对：{got!r}" + (f"（第 {attempt} 次）" if attempt > 1 else ""))
            return group
        current = _which_group(got)
        if current is None:
            log(f"[warn] 第 {attempt} 次选 Stock Group 后框里是 {got!r}，认不出是哪个分组，从头再选")
            moves = GROUPS.index(group)
        else:
            moves = GROUPS.index(group) - GROUPS.index(current)
            log(f"[warn] 第 {attempt} 次选成了 {current!r}，期望 {group!r}，重新打开后移动 {moves:+d} 行")
        activate(inv, maximize=True)
    raise RuntimeError(f"Stock Group 选择失败：期望 {group!r}，框里是 {got!r}（不上传，避免明细进错分组）")


def open_inventory(form):
    """Print → Upload Items from Excel，打开 Inventory 页。"""
    if not open_menu((356, 986), "WindowsForms10.Window.20808", 5, 5, 3.0):
        raise RuntimeError("Print 菜单未弹出")
    log("第13步 Print → Upload Items from Excel")
    drain_dialogs("Inventory")
    inv = wait_for("Inventory List to Upload", 30)
    if inv is None:
        raise RuntimeError("inventory window missing")
    activate(inv, maximize=True)
    time.sleep(0.8)
    return inv


def close_inventory(inv):
    """点 Back 关闭 Inventory，并确认窗口真的消失。关不掉会阻塞后续保存。"""
    activate(inv, maximize=True)
    time.sleep(0.5)
    click(36, 980, 1.8)
    drain_dialogs("关闭 Inventory")
    for _ in range(20):
        if find("Inventory List to Upload") is None:
            return True
        time.sleep(0.4)
    return False


class NeedsHumanReview(RuntimeError):
    """流程停在保存前，等待人工确认；批处理会停下来，不再往下跑。"""


class SkipInvoice(RuntimeError):
    """本票救不回来，跳过它继续下一张（不阻塞整批）。

    注意：跳过的票已经消耗了一个预分配凭证号（ERP 不会自动取消），
    调用方要记账号空洞，下一票开始前重新读号。
    """

    def __init__(self, message, voucher_no: str = ""):
        super().__init__(message)
        self.voucher_no = voucher_no


# Ledger Account 对话框坐标见 create_supplier 内的 plan 表（实测标定，1920×1080）。


def fill_simple(win, x, y, text, label):
    """表单式填写：双击进入编辑态后粘贴，不做 tab 跳转，避免触发整表校验。"""
    activate(win)
    double_click(x, y, 0.3)
    keys.chord("ctrl", "a")
    keys.tap("back")
    paste(text)
    keys.chord("ctrl", "v", pause=0.15)
    time.sleep(0.4)
    log(f"  {label} <- {text[:26]}")



# ---- Ledger Account 字段表：坐标 → 票面字段 ----
# 坐标是**实测输入框中心**（对话框固定 rect (459,83)-(1460,938)，1920×1080 / DPI 125%）。
# 原来标的是框左上角，贴边双击常进不了编辑态；Supplier Other ID 处还叠着两个 EDIT，
# 旧坐标 (1290,545) 命中的是那个空框，读回来永远是空、每次都被当成缺字段重填。
LEDGER_FIELDS = [
    ((1005, 293), "account_head_name", "Account Head Name (EN)"),
    ((1017, 340), "account_head_arabic", "Account Head (Arabic)"),
    ((743, 495), "supplier_name_en", "Supplier Name (EN)"),
    ((1215, 496), "supplier_name_arabic", "Supplier Name (Arabic)"),
    ((616, 553), "supplier_vat", "Supplier VAT"),
    ((1210, 554), "supplier_other_id", "Supplier Other ID"),
    ((743, 607), "street_name", "Address Street"),
    ((1216, 609), "street_name_arabic", "Address Street (Arabic)"),
    ((743, 660), "additional_address", "Additional Address"),
    ((1215, 661), "additional_address_arabic", "Additional Address (Arabic)"),
    ((598, 714), "building_number", "Building Number"),
    ((825, 714), "client_city", "Client City"),
    ((1215, 715), "client_city_arabic", "Client City (Arabic)"),
    ((598, 768), "additional_number", "Additional Number"),
    ((825, 768), "province_state", "Province / State"),
    ((1215, 770), "province_arabic", "Province (Arabic)"),
    ((596, 822), "postal_code", "Postal Code"),
    ((824, 822), "district_neighborhood", "District / Neighborhood"),
    ((1122, 823), "neighborhood_arabic", "Neighborhood (Arabic)"),
]

# 英文地址框不支持阿语：写进去会存成「????」（2026-12-03 夜里新建的 L02351 就是这样）
_ENGLISH_ONLY = ("street_name", "additional_address", "client_city", "province_state", "district_neighborhood",
                 # 用户 2026-12-05：供应商英文名也不能写成阿语（原来票面没英文名时拿阿语名顶上）
                 "account_head_name", "supplier_name_en")


def upload_text(line) -> tuple[str, str]:
    """上传前最后一道：描述、单位不带阿语进 ERP（用户 2026-12-05）。返回 (描述, 单位)。

    生成阶段已处理过；这里兜住人工改过的数据和旧数据。描述英阿混写只留英文，纯阿语描述原样（总比空着好）；
    单位能对照就换英文，换不了用保底单位（服务类 LOT，其余 PCS）。"""
    from quickdice.erp.entrydata import english_only
    from quickdice.erp.units import default_unit, english_unit
    desc = str(line.get("description") or "")
    if re.search(r"[؀-ۿ]", desc) and re.search(r"[A-Za-z]{2}", desc):
        desc = english_only(desc) or desc
    unit = str(line.get("unit") or "").strip()
    if re.search(r"[؀-ۿ]", unit):
        unit = english_unit(unit) or default_unit(desc)
    return desc, unit


def english_supplier_name(entry) -> str:
    """供应商英文名：票面英文名 → 名称里的英文部分（常见「阿语名\\n英文名」写在一起）；都没有返回空串，不编造。"""
    details = entry.get("supplier_details") or {}
    for value in (details.get("supplier_name_en"), details.get("account_head_name"), entry.get("supplier_name")):
        text = re.sub(r"[؀-ۿݐ-ݿﭐ-﷿ﹰ-﻿]+", " ", str(value or ""))
        text = re.sub(r"\s+", " ", text).strip(" -/|,.()")
        if len(re.sub(r"[^A-Za-z]", "", text)) >= 3:
            return text
    return ""

# DevExpress 的 Update / Close 是自绘按钮：没有 BUTTON class，也没有 window_text，
# 按文本枚举永远找不到（实测整个对话框 69 个有文本控件里没有按钮）。
# 偏移按对话框 rect (459,83)-(1460,938) 实测标定，用窗口相对坐标，位置变化也能跟上。
LEDGER_BUTTONS = {
    "update": (60, 823),
    "close": (175, 823),
    # 新建供应商标**推断**：DevExpress 建档窗左下角第一个按钮与编辑窗同位置。
    # 没有新供应商样本，首次真机走这条路径时重点看日志。
    "save": (60, 823),
}

# 票面细节键 → Ledger 字段键（识别结果里英文/阿语各一份）
DETAIL_ALIASES = {
    "account_head_name": ("account_head_name", "supplier_name_en"),
    "supplier_name_en": ("supplier_name_en", "supplier_name"),
    "supplier_name_arabic": ("supplier_name_arabic", "supplier_name"),
    "street_name": ("street_name",),
    "street_name_arabic": ("street_name_arabic",),
    "additional_address": ("additional_address",),
    "additional_address_arabic": ("additional_address_arabic",),
    "building_number": ("building_number",),
    "additional_number": ("additional_number",),
    "postal_code": ("postal_code",),
    "client_city": ("client_city",),
    "client_city_arabic": ("client_city_arabic",),
    "province_state": ("province_state",),
    "province_arabic": ("province_arabic",),
    "district_neighborhood": ("district_neighborhood",),
    "neighborhood_arabic": ("neighborhood_arabic",),
    "supplier_vat": ("supplier_vat", "supplier_vat_number"),
    "supplier_other_id": ("supplier_other_id",),
}


def _detail_value(details, key):
    for alias in DETAIL_ALIASES.get(key, (key,)):
        value = (details or {}).get(alias)
        if value:
            return str(value).strip()
    return ""


def _ledger_edits(win):
    """返回 Ledger 窗口里所有 EDIT 控件及其屏幕矩形。

    Ledger 对话框同一坐标上叠着隐藏 EDIT，这里全部保留，
    由 read_ledger_values 用"取第一个有值"的规则消歧。
    """
    out = []
    for child in win.descendants():
        try:
            if "EDIT" not in child.class_name().upper():
                continue
            out.append((child.rectangle(), child))
        except Exception:
            continue
    return out


def read_ledger_values(win):
    """按坐标把每个字段的当前值读出来。

    同一坐标可能叠着多个 EDIT（含隐藏框和只读镜像框），取第一个有文本的：
    只要有任何一个框填了值，就说明这个字段不是空的，不会重复补写。
    """
    edits = _ledger_edits(win)
    values = {}
    for (x, y), key, _label in LEDGER_FIELDS:
        found = ""
        for rect, child in edits:
            if rect.left <= x <= rect.right and rect.top <= y <= rect.bottom:
                try:
                    text = (child.window_text() or "").strip()
                except Exception:
                    text = ""
                if text:
                    found = text
                    break
        values[key] = found
    return values


def _click_ledger_button(win, label):
    """点 Ledger 对话框底部的 Update / Close。

    这两个按钮是 DevExpress 自绘的，枚举拿不到文本，只能按窗口相对坐标点。
    现场确认：鼠标停在按钮上会发黄（hover 激活态），移上去停 1.5s 再按更稳。
    点完由调用方用 _wait_ledger_closed 判断是否生效。
    """
    offset = LEDGER_BUTTONS.get(label.lower())
    if offset is None:
        return False
    rect = win.rectangle()
    x, y = rect.left + offset[0], rect.top + offset[1]
    keys.move(x, y, 0.2)
    time.sleep(1.5)
    click(x, y, 1.5)
    return True


def _wait_ledger_closed(seconds=90):
    """等 Ledger 对话框真正关闭（连续 4 次约 2s 看不到才算）。

    ERP 保存时会先把窗口藏起来再销毁，只看一眼不在就返回，会把「还在写」
    当成「已完成」，后面的坐标操作全部错位（2026-11-19 现场观察到这个现象）。
    """
    deadline = time.time() + seconds
    absent = 0
    while time.time() < deadline:
        if find("Ledger Account") is None:
            absent += 1
            if absent >= 4:
                return True
        else:
            absent = 0
        time.sleep(0.5)
    return False


def pick_complete_supplier(form, candidates, invoice):
    """同一 VAT 登记了多个台账时，逐个打开详情页比较已填字段，选最齐全的那个。

    判定依据是详情页里非空输入框的数量——字段越全说明建档越完整，
    重复建档通常有一个是残缺的（只有代码和名字）。
    """
    best_code, best_score = "", -1
    for code in candidates:
        set_field(form, 660, 114, code, f"候选供应商 {code}")
        click(769, 110, 2.0)  # 笔图标 → 打开该供应商详情
        win = wait_for("Ledger Account", 40)
        if win is None:
            log(f"[warn] 候选 {code} 详情页未打开")
            continue
        activate(win)
        time.sleep(1.5)
        for _ in range(15):
            if sum(1 for c in win.descendants() if "EDIT" in c.class_name().upper()) >= 8:
                break
            time.sleep(1.0)
        score = 0
        for child in win.descendants():
            try:
                if "EDIT" in child.class_name().upper() and child.window_text().strip():
                    score += 1
            except Exception:
                continue
        log(f"  候选 {code} 已填字段 {score}")
        try:
            win.close()
        except Exception:
            pass
        time.sleep(1.0)
        handle_dialogs("关闭详情")
        if score > best_score:
            best_code, best_score = code, score
    if not best_code:
        raise RuntimeError(f"候选供应商均无法打开详情：{candidates}")
    log(f"[info] 选定 {best_code}（已填 {best_score} 个字段，最完整）")
    return best_code



SUPPLIER_CODE_RE = re.compile(r"^L\d{3,}$", re.I)     # 供应商代码只有 L 开头（CLAUDE.md 3.3）


def read_supplier_code(form):
    """读表单 Supplier Code 输入框（660,114）里的代码；只认 L 开头加数字，别的一律当没读到。

    2026-12-06 实测票号 3：建档后同一行坐标范围里的 Voucher Date 框先被读到，代码被当成「13-Dec-2026」
    写进 Suppliers.xlsx（11-29 也出过「01-Nov-2026」）。读到非代码就返回空，调用方会继续等回填。"""
    for _r, text in edits(form):
        if _r.left < 700 and 95 < _r.top < 135:
            value = (text or "").strip()
            if value and SUPPLIER_CODE_RE.match(value):
                return value
    return ""


def sync_supplier_fields(form, entry, replace_if_vat_differs=False):
    """打开老供应商的 Ledger Account，核对票面字段：空着的补上，已有值不覆盖。

    只补空字段是刻意的——不覆盖财务此前手工维护过的内容。
    replace_if_vat_differs（R-76，用户 2026-11-25）：新建时 ERP 报同名已存在、改用老代码的情况——
    老档案 VAT 与票面相同就照常只补空；不同就把票面有值且不同的字段全部替换成新票数据（含 VAT）。
    """
    import os
    if os.environ.get("QUICKDICE_SYNC_SUPPLIER", "1") == "0":
        return
    details = entry.get("supplier_details") or {}
    if not details:
        log("[warn] 票面没有供应商明细字段，跳过台账核对")
        return
    click(769, 110, 2.0)                      # 笔图标 → 打开详情
    win = wait_for("Ledger Account", 40)
    if win is None:
        log("[warn] Ledger Account 未打开，跳过核对")
        return
    activate(win)
    time.sleep(1.5)
    for _ in range(20):
        if len(_ledger_edits(win)) >= 8:
            break
        time.sleep(0.6)

    current = read_ledger_values(win)
    replace = False
    if replace_if_vat_differs:
        old_vat = _vat_digits(current.get("supplier_vat"))
        new_vat = _vat_digits(entry.get("supplier_vat") or _detail_value(details, "supplier_vat"))
        if new_vat and old_vat != new_vat:
            replace = True
            log(f"[warn] 同名老供应商 VAT {old_vat or '(空)'} ≠ 票面 {new_vat}：按用户规则用新票数据替换老档案")
            _TICKET_WARNINGS.append(f"同名老供应商 VAT {old_vat or '(空)'} 与票面 {new_vat} 不同，已用新票数据替换老档案，请抽查")
        else:
            log(f"[info] 同名老供应商 VAT 与票面一致（{new_vat}），直接使用")
    to_fill = []
    diffs = 0
    blank_both = 0
    for (x, y), key, label in LEDGER_FIELDS:
        want = _detail_value(details, key)
        if key == "supplier_vat" and not want:
            want = str(entry.get("supplier_vat") or "").strip()
        if key in ("account_head_name", "supplier_name_en") and (not want or re.search(r"[؀-ۿ]", want)):
            want = english_supplier_name(entry)          # 英文名框只补英文；取不到就不补（2026-12-05）
        if key == "account_head_arabic" and not want:
            # 用户 2026-12-05 截图指出：L05299 的 Account Head (In Arabic) 空着就点了 Update。
            # 原来这个框在票面细节里没有对应键，永远「票面无值」不补。优先用台账已有的阿语供应商名，
            # 保持同一档案前后一致；台账也没有才用票面阿语名
            want = (current.get("supplier_name_arabic") or "").strip() or _detail_value(details, "supplier_name_arabic")
        have = (current.get(key) or "").strip()
        if key in _ENGLISH_ONLY and re.search(r"[\u0600-\u06FF]", want):
            continue
        if want and not have:
            to_fill.append(((x, y), want, label))
        elif replace and want and have and _norm(want) != _norm(have):
            to_fill.append(((x, y), want, label))
            log(f"  [replace] {label}: 台账「{have[:18]}」 → 票面「{want[:18]}」")
        elif want and have and _norm(want) != _norm(have):
            diffs += 1
            log(f"  [diff] {label}: 台账「{have[:18]}」 票面「{want[:18]}」，保留台账值")
        elif not want and not have:
            blank_both += 1
    # 全量核对结果要打出来：只打印差异会让人以为「没核对」（2026-11-20 用户质疑）。
    log(f"[info] 供应商台账已核对 {len(LEDGER_FIELDS)} 个字段："
        f"票面有值台账空 {len(to_fill)} 个、有差异保留台账 {diffs} 个、两边都空 {blank_both} 个")
    if not to_fill:
        log("[info] 供应商台账无需补空")
        _click_ledger_button(win, "Close")
        if not _wait_ledger_closed(30):
            raise RuntimeError("供应商台账 Close 后窗口未关闭，停止本票以免后续点击错位")
        return

    log(f"[info] 补齐 {len(to_fill)} 个空字段：" + "、".join(label for _, _, label in to_fill))
    other_id_value = ""
    for (x, y), value, label in to_fill:
        if label == "Supplier Other ID":
            other_id_value = value       # 这个字段改用方向键，见下
            continue
        fill_simple(win, x, y, value, label)
    if other_id_value:
        # 该位置叠着两个 EDIT，坐标双击容易点到空框；改走「Other ID Type → 右方向键 → 输入」。
        # 2026-11-19 用户确认：重选一次 C.R. 不影响，实际来来回回就是选这个。
        keys.click(1175, 544, 1.6)
        time.sleep(0.5)
        keys.tap("c", 0.5)
        keys.tap("enter", 0.8)
        keys.tap("right", 0.4)
        paste(other_id_value)
        keys.chord("ctrl", "v", pause=0.15)
        time.sleep(0.4)
        log(f"  Supplier Other ID <- {other_id_value[:20]}（经 Other ID Type 方向键进入）")
    _click_ledger_button(win, "Update")
    drain_dialogs("更新供应商")
    # ERP 提交台账要走服务器，网络慢时实测 99 秒才回；原来等 90 秒就判失败，
    # 实际上更新已经成功（2026-11-21 实测）。给到 200 秒。
    if _wait_ledger_closed(200):
        log("[info] 供应商台账已更新")
    else:
        # 台账窗口挡在表单前面会让后续所有坐标点击错位（实测生效日期写成了今天），
        # 宁可本票失败也不能带着它继续跑。
        raise RuntimeError("供应商台账 Update 后窗口未关闭，停止本票")



def _vat_digits(value):
    """VAT 单元格 / 票面 VAT → 纯数字字符串，用于判重。认不出返回 ""。

    台账 VAT 列类型混杂（2026-11-22 实测 1820 行：int 1698、str 65、空 57），
    旧代码直接对单元格 .strip()，遇到第一行 int 就 AttributeError，追加永远失败（A1）。
    这里统一成数字串：int / 整数值 float / 带空格或横线的 str / 阿拉伯-印度数字都能比上。
    """
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, float):
        if not value.is_integer():
            return ""
        value = int(value)
    if isinstance(value, int):
        return str(value)
    import unicodedata
    return "".join(str(unicodedata.decimal(ch)) for ch in str(value)
                   if unicodedata.decimal(ch, None) is not None)


# 本票期间的「调用方必须知道」的问题。enter() 开头清空，finish() 挂到返回结果的 warnings 上，
# batch_entry 据此打 [error] 并写进 BATCH-RUN 记录。不影响本票 ok（凭证已保存，改成失败会被重录）。
_TICKET_WARNINGS = []


def _reference_failed(message):
    """台账追加没成功：打醒目错误日志，并登记给调用方。"""
    text = f"台账追加失败，下次同一家会重复建档，请人工把它补进 Suppliers.xlsx：{message}"
    log(f"[error] {text}")
    _TICKET_WARNINGS.append(text)
    return "failed"


def lookup_reference_supplier(raw_vat):
    """建档前再查一次 Suppliers.xlsx：同一 VAT 已有代码（L 开头）就直接用，不重复建档。

    用户 2026-11-25 要求：同一新供应商的多张票只建一次档。同批内已由 enter() 改写 data 处理；
    这里补跨批：录入数据是上一批建档之前生成的，重跑时 supplier_account 仍为空，但台账里已追加了新代码。
    返回代码或 ""；台账读不了也返回 ""（照旧建档，不阻断）。"""
    import os
    vat = _vat_digits(raw_vat)
    root = Path(os.environ.get("QUICKDICE_REFERENCE_ROOT") or "")
    book = root / "Suppliers.xlsx"
    if not vat or not book.is_file():
        return ""
    try:
        from openpyxl import load_workbook
        wb = load_workbook(book, read_only=True)
        try:
            for row in wb.active.iter_rows(min_row=2, values_only=True):
                if len(row) > 3 and _vat_digits(row[3]) == vat:
                    code = str(row[0] or "").strip()
                    if code.upper().startswith("L"):
                        return code
        finally:
            wb.close()
    except Exception as exc:
        log(f"[warn] 建档前查台账失败（照旧建档）：{type(exc).__name__}: {exc}")
    return ""


def append_reference_supplier(entry, code="", replace=False):
    """建档后把这家供应商追加到 Reference-Data/<公司>/Suppliers.xlsx。

    不追加的话，下次同一家还会被判成"未登记"，重复建档。
    台账列：Account Code / Supplier Account / Account Head (Arabic) / SupplierVATNo / RecordStatus

    返回 "appended" / "exists" / "failed"。failed 时已打 [error] 并登记到 _TICKET_WARNINGS。
    """
    import os
    from openpyxl import load_workbook
    company = (os.environ.get("QUICKDICE_COMPANY") or "").strip()
    root = Path(os.environ.get("QUICKDICE_REFERENCE_ROOT") or "")
    if not company or not root.is_dir():
        return _reference_failed("未配置公司名称或参考资料目录")
    book = root / "Suppliers.xlsx"
    if not book.is_file():
        return _reference_failed(f"找不到 {book}")
    details = entry.get("supplier_details") or {}
    arabic = (details.get("supplier_name_arabic") or entry.get("supplier_name") or "").strip()
    raw_vat = entry.get("supplier_vat")
    vat = _vat_digits(raw_vat)
    if not arabic or not vat:
        return _reference_failed(f"缺阿语名称或 VAT（代码 {code}，VAT {raw_vat!r}）")
    # 写入类型跟台账大多数行一致：纯数字且不以 0 开头 → int（实测 1698/1820 行是 int）。
    # references.load_references 读台账时做 str(cell).strip()，int 读回就是同样的数字串，
    # 与 best_match 对票面 VAT 的 normalize 结果相等，下一批能按 VAT 命中。
    # 沙特 VAT 15 位 < 2^53，存数字不丢精度；以 0 开头的存 int 会丢前导零，保留成 str。
    cell_vat = int(vat) if not vat.startswith("0") else vat
    try:
        if not SUPPLIER_CODE_RE.match(str(code or "").strip()):
            return _reference_failed(f"供应商代码 {code!r} 不是 L 开头的代码，不写台账（VAT {vat}）")
        wb = load_workbook(book)
        ws = wb.active
        for row in ws.iter_rows(min_row=2):
            if len(row) > 3 and _vat_digits(row[3].value) == vat:
                old = str(row[0].value or "").strip()
                if SUPPLIER_CODE_RE.match(old) and not (replace and old.upper() != str(code).strip().upper()):
                    log("[info] 台账里已有该 VAT，跳过追加")
                    return "exists"
                if SUPPLIER_CODE_RE.match(old):
                    # R-106：强制新建后，老代码在 ERP 里选不上，台账改用新代码
                    row[0].value = code
                    wb.save(book)
                    log(f"[warn] 台账里该 VAT 的老代码 {old} 在 ERP 里选不上，已改为新建的 {code}")
                    return "appended"
                # 同一 VAT 那行的代码是坏值（如日期）：改成真代码，不再跳过（2026-12-06）
                row[0].value = code
                wb.save(book)
                log(f"[warn] 台账里该 VAT 的代码是 {old!r}，已改为 {code}")
                return "appended"
        # 第二列是英文名，不写阿语（2026-12-05）：用和建档同一个取法，取不到就留空
        ws.append([code, english_supplier_name(entry), arabic, cell_vat, ""])
        wb.save(book)
        log(f"[info] 已追加供应商到 {book.name}（VAT {vat}）")
        return "appended"
    except Exception as exc:
        return _reference_failed(f"{book.name}（VAT {vat}）{type(exc).__name__}: {exc}")


def _cursor_pos():
    class POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]
    point = POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(point))
    return (point.x, point.y)


def _wait_mouse_idle(seconds=30, timeout=900, stage="新供应商"):
    """鼠标连续静止 seconds 秒，视为人工确认通过。

    用户 2026-11-21 要求：新供应商建档保存前必须人工过目确认，
    鼠标停住 30 秒不动就等于点头同意，不用点任何按钮。
    """
    log(f"[wait] {stage} 已填好，等你确认：鼠标静止 {seconds} 秒即保存")
    deadline = time.time() + timeout
    last = _cursor_pos()
    still = time.time()
    while time.time() < deadline:
        pos = _cursor_pos()
        if pos != last:
            last = pos
            still = time.time()
        elif time.time() - still >= seconds:
            log(f"[ok] 鼠标已静止 {seconds} 秒，继续保存")
            return True
        time.sleep(0.4)
    log(f"[warn] 等满 {timeout} 秒未确认，放弃本次建档")
    return False


_EXISTING_LEDGER = {"code": ""}


def _use_existing_ledger(win, name):
    """ERP 说同名台账已存在：关掉新建窗口（不保存），返回已有代码。"""
    code = _EXISTING_LEDGER["code"]
    log(f"[info] ERP 提示「{name[:20]}」已在会计科目里（Ledger No: {code}），不新建，直接用 {code}")
    _click_ledger_button(win, "Close")
    time.sleep(1.0)
    drain_dialogs("放弃建档（已有台账）")
    if not _wait_ledger_closed(30):
        raise RuntimeError(f"已有台账 {code}，但新建窗口关不掉")
    _TICKET_WARNINGS.append(f"供应商按 ERP 提示的已有台账 {code} 录入（同名已存在），请抽查 VAT 是否一致")
    return code


def create_supplier(form, entry):
    """票面供应商未登记时新建 Ledger Account。

    只填票面确实存在的字段，不编造（Group VAT No 绝不写）。
    填完直接 Save（2026-11-19 用户决定全自动）；票面缺必填项时由 ERP 拦下，
    本票记失败并在日志里写明是哪个字段被拦。
    """
    name = (entry.get("supplier_name") or "").strip()
    vat = (entry.get("supplier_vat") or "").strip()
    # 本公司自己的 VAT：出现在「供应商 VAT」上说明模型把买卖双方串了，
    # 建出来的档案是错的（2026-11-21 实测 INV/2026/04595）。直接拒绝，交人工。
    buyer_vat = str(entry.get("company_vat") or current_company_vat()).strip()
    if vat and vat == buyer_vat:
        raise RuntimeError(f"供应商 VAT 与本公司一致（{vat}），识别串行，禁止建档")
    log(f"### 新建供应商：{name[:30] or '(无名称)'}  VAT={vat or '(无)'}")

    click(794, 110, 2.0)  # Supplier Code 右侧绿色 +
    win = wait_for("Ledger Account", 40)
    if win is None:
        raise RuntimeError("Create / Edit Ledger Account 未打开")
    activate(win)
    for _ in range(20):
        if sum(1 for c in win.descendants() if "EDIT" in c.class_name().upper()) >= 8:
            break
        time.sleep(1.0)

    details = entry.get("supplier_details") or {}
    is_arabic = bool(re.search(r"[\u0600-\u06FF]", name))
    # \u82F1\u6587\u540D\u6846\u7EDD\u4E0D\u5199\u963F\u8BED\uFF08\u7528\u6237 2026-12-05\uFF09\uFF1A\u6CA1\u6709\u82F1\u6587\u540D\u65F6\u5148\u4ECE\u540D\u79F0\u91CC\u53D6\u82F1\u6587\u90E8\u5206\uFF0C\u53D6\u4E0D\u5230\u5C31\u4E0D\u5EFA\u6863\u3001\u5199\u6E05\u539F\u56E0
    en_value = english_supplier_name(entry)
    if not en_value:
        _click_ledger_button(win, "Close")
        time.sleep(1.0)
        drain_dialogs("\u653E\u5F03\u5EFA\u6863\uFF08\u65E0\u82F1\u6587\u540D\uFF09")
        raise RuntimeError(f"\u65B0\u4F9B\u5E94\u5546\u300C{name[:24]}\u300D\u7968\u9762\u6CA1\u6709\u82F1\u6587\u540D\uFF0C\u82F1\u6587\u540D\u6846\u4E0D\u80FD\u5199\u963F\u8BED\uFF0C\u672A\u5EFA\u6863\uFF1B\u8BF7\u8865\u82F1\u6587\u540D\u540E\u91CD\u5F55")
    # 票面印的就是阿语名时直接用它；识别补的阿语名可能是从英文音译的（2026-12-03 L02354：التقدم 被写成 أدفانس）
    pure_arabic = is_arabic and not re.search(r"[A-Za-z]", name)
    ar_value = (name if pure_arabic else "") or details.get("supplier_name_arabic") or (name if is_arabic else "")

    # 坐标统一取自 LEDGER_FIELDS（实测输入框中心），不再维护第二套贴边界的旧坐标
    coords = {key: xy for xy, key, _label in LEDGER_FIELDS}
    plan = [
        (coords["account_head_name"], en_value or ar_value, "Account Head Name (EN)"),
        (coords["account_head_arabic"], ar_value or en_value, "Account Head (Arabic)"),
        (coords["supplier_name_en"], en_value or ar_value, "Supplier Name (EN)"),
        (coords["supplier_name_arabic"], ar_value or en_value, "Supplier Name (Arabic)"),
        (coords["supplier_vat"], vat, "Supplier VAT"),
        (coords["street_name"], details.get("street_name", ""), "Address - Street Name"),
        (coords["street_name_arabic"], details.get("street_name_arabic", ""), "Address Street (Arabic)"),
        (coords["additional_address"], details.get("additional_address", ""), "Address - Additional Address"),
        (coords["additional_address_arabic"], details.get("additional_address_arabic", ""), "Additional Address (Arabic)"),
        (coords["building_number"], details.get("building_number", ""), "Building Number"),
        (coords["client_city"], details.get("client_city", ""), "Client City"),
        (coords["client_city_arabic"], details.get("client_city_arabic", ""), "Client City (Arabic)"),
        (coords["additional_number"], details.get("additional_number", ""), "Additional Number"),
        (coords["province_state"], details.get("province_state", ""), "Province / State"),
        (coords["province_arabic"], details.get("province_arabic", ""), "Province (Arabic)"),
        (coords["postal_code"], details.get("postal_code", ""), "Postal Code"),
        (coords["district_neighborhood"], details.get("district_neighborhood", ""), "District / Neighborhood"),
        (coords["neighborhood_arabic"], details.get("neighborhood_arabic", ""), "Neighborhood (Arabic)"),
    ]
    _EXISTING_LEDGER["code"] = ""
    english = {coords[k] for k in _ENGLISH_ONLY}
    for (x, y), value, label in plan:
        if not value:
            continue
        if (x, y) in english and re.search(r"[\u0600-\u06FF]", str(value)):
            log(f"  {label} 是阿语，英文框存不了（会变成 ????），留空")
            continue
        fill_simple(win, x, y, value, label)
        if _EXISTING_LEDGER["code"]:
            return _use_existing_ledger(win, name)

    # Other ID Type：只有票面确实给了证件号才选类型，否则留空（不做无依据的猜测）。
    if details.get("supplier_other_id"):
        keys.click(1175, 544, 1.6)
        time.sleep(0.5)
        keys.tap("c", 0.5)
        keys.tap("enter", 0.8)
        log("  Other ID Type <- Commercial Registration")
        # 选完类型按右方向键跳到同行的 Supplier Other ID 输入框，直接输入。
        # 比坐标双击稳：那个位置叠着两个 EDIT，容易点到空框（2026-11-19 用户现场验证的方法）。
        keys.tap("right", 0.4)
        paste(details["supplier_other_id"])
        keys.chord("ctrl", "v", pause=0.15)
        time.sleep(0.4)
        log(f"  Supplier Other ID <- {details['supplier_other_id'][:20]}")

    # Country Code：点输入框中间展开，逐字 s → a 定位 Saudi Arabia，回车确认。
    # 全程绝不能截屏或枚举窗口——任何多余操作都会立即关闭下拉。
    # 2026-12-05 实测：框中心是 (1320, 822)；原来的 (1362, 812) 贴着上边框，12-03 夜里新建的 3 家国家全是空的
    keys.click(1320, 822, 0.5)
    time.sleep(0.5)
    keys.tap("s", 0.5)
    keys.tap("a", 0.5)
    time.sleep(0.5)
    keys.tap("enter", 0.8)
    log("  Country Code <- Saudi Arabia")
    time.sleep(0.8)

    # 新供应商建档要人工过目：鼠标静止 30 秒视为确认，确认不了就不保存本票。
    if not _wait_mouse_idle(30, stage=f"新供应商「{name[:16]}」"):
        _click_ledger_button(win, "Close")
        time.sleep(1.0)
        drain_dialogs("放弃建档")
        raise RuntimeError("新供应商未获确认，本票跳过")

    # 填完直接 Save，全自动。票面缺必填项时由 ERP 拦下，本票记失败。
    if not _click_ledger_button(win, "Save"):
        raise RuntimeError("Ledger Account 上找不到 Save 按钮")
    return _finish_ledger_save(win, name)


def _finish_ledger_save(win, name):
    """点了 Ledger 的 Save 之后：判定建档成功 / 已有同名台账 / 被拦。"""
    drain_dialogs("保存供应商")
    if _EXISTING_LEDGER["code"]:
        return _use_existing_ledger(win, name)
    if not _wait_ledger_closed(120):
        texts = drain_dialogs("供应商校验")
        if _EXISTING_LEDGER["code"]:
            return _use_existing_ledger(win, name)
        if any("saved successfully" in str(t).lower() for t in texts):
            # 2026-12-07 凌晨实测（2341）：慢网下先弹 Error Occured，124s 后才弹
            # 「Account Ledger Information Saved Successfully.」挡着窗口关闭；原来一律当「保存被拦」抛错，
            # 原票重录又建了一次同名供应商。ERP 明说已保存 = 成功：点掉提示后等窗口关，关不了就点 Close
            log("[info] ERP 已提示「Account Ledger Information Saved Successfully」（慢网晚到），按建档成功继续")
            if not _wait_ledger_closed(90):
                _click_ledger_button(win, "Close")
                time.sleep(1.0)
                drain_dialogs("供应商已保存后关窗")
        else:
            hint = "；".join(t[:60] for t in texts[:3]) or "表单未关闭"
            raise RuntimeError(f"新建供应商「{name[:20]}」保存被拦：{hint}")
    log(f"[info] 供应商「{name[:24]}」已建档并保存")


def mark_invoice_failed(entry, note):
    """给源 PDF 文件名加中文备注，便于事后一眼看出哪张没进去。

    例：`2026-11-19=152063.pdf` → `2026-11-19=152063（明细无法上传）.pdf`
    改名失败只记日志，绝不阻断批处理。
    """
    src = Path(str(entry.get("source_pdf") or ""))
    if not src.is_file():
        log(f"[warn] 找不到源 PDF，无法加备注：{src}")
        return ""
    if note and note in src.stem:
        return str(src)
    target = src.with_name(f"{src.stem}（{note}）{src.suffix}")
    if target.exists():
        target = src.with_name(f"{src.stem}（{note}）{int(time.time())}{src.suffix}")
    try:
        src.rename(target)
    except OSError as exc:
        log(f"[warn] 源文件改名失败：{type(exc).__name__}: {exc}")
        return ""
    entry["source_pdf"] = str(target)
    log(f"[skip] 源文件已改名：{target.name}")
    return str(target)


def close_form(win):
    """关闭一个**没有业务数据**的窗口（Document Viewer、Inventory 暂存表等）。

    严禁用它关 VAT Purchase Edit Form：实测（2026-11-19）ERP 收到 WM_CLOSE
    会把当前单据**保存**下来，而不是丢弃——7 次演练因此在 Register 里留下
    7 张 Not Processed 的垃圾凭证（019858~019864）。表单请用 discard_form。
    """
    if win is None:
        return False
    try:
        win32gui.PostMessage(win.handle, 0x0010, 0, 0)   # WM_CLOSE
        return True
    except Exception as exc:
        log(f"[warn] WM_CLOSE 关闭窗口失败：{type(exc).__name__}")
        return False


def close_stuck_overlays(step="", wait=60.0):
    """ERP 卡住的「加载中」遮罩：无标题、铺满全屏、几乎没有子控件、把表单和主窗口都禁用的模态窗口。

    2026-11-24 实测（153 失败后）：遮罩一直不消失，ERP 不忙（CPU 2%、不是无响应），表单被禁用，
    清场点 Back 毫无反应，后面每张都失败。先等 wait 秒看它自己消失，还在就只对遮罩发 WM_CLOSE
    （绝不对表单发：表单收到 WM_CLOSE 会被 ERP 当成保存）。返回关掉的个数。
    """
    try:
        import win32gui
    except Exception:
        return 0
    pids = erp_pids()

    def overlays():
        found = []
        for w in windows():
            try:
                if pids and w.process_id() not in pids:
                    continue
                if (w.window_text() or "").strip():
                    continue
                r = w.rectangle()
                if r.width() < 1500 or r.height() < 900:
                    continue
                kids = []
                win32gui.EnumChildWindows(w.handle, lambda c, acc: acc.append(c), kids)
                if len(kids) > 3 or not user32.IsWindowEnabled(w.handle):
                    continue
                found.append(w.handle)
            except Exception:
                continue
        return found

    form = find("VAT Purchase Edit Form")
    try:
        if form is None or user32.IsWindowEnabled(form.handle):
            return 0                      # 表单可用：没有被遮罩锁住
    except Exception:
        return 0
    if not overlays():
        return 0
    log(f"[warn] ERP 有遮罩挡住表单（{step}），等它消失（最多 {wait:.0f}s）")
    deadline = time.time() + wait
    while time.time() < deadline:
        if not overlays():
            log("[info] 遮罩已自行消失")
            return 0
        time.sleep(2.0)
    closed = 0
    for h in overlays():
        win32gui.PostMessage(h, 0x0010, 0, 0)          # WM_CLOSE：只对遮罩
        closed += 1
    log(f"[warn] 遮罩 {wait:.0f}s 不消失，已关闭 {closed} 个（只关遮罩，不碰表单）")
    time.sleep(2.0)
    return closed


def edit_forms():
    """所有打开着的 VAT Purchase Edit Form（可能不止一个）。"""
    out = []
    for w in windows():
        try:
            if "VAT Purchase Edit Form" in (w.window_text() or ""):
                # 异常框标题和表单同名：按「继续 / 退出」按钮排除，不能当表单去点 Back（2026-11-24 实测）
                if _is_exception_dialog(w.handle):
                    continue
                out.append(w)
        except Exception:
            continue
    return out


def top_edit_form():
    """可以操作的那个编辑表单：没被禁用的优先。

    2026-11-24 实测：同时开着两个编辑表单时，后开的是模态的，会把前一个和主窗口都禁用；
    原来 find() 拿到被禁用的那个，在它上面点 Back 毫无反应，连试 3 次都判「无法放弃」，整批每张都卡在清场。
    """
    forms = edit_forms()
    for w in forms:
        try:
            if user32.IsWindowEnabled(w.handle):
                return w
        except Exception:
            continue
    return forms[0] if forms else None


def discard_form(form):
    """放弃当前单据（不保存），返回这个表单是否已确认关闭。

    绝不能发 WM_CLOSE —— ERP 会把它当保存。只能点 Back（放弃）：
    先试已知的三个坐标位置，每次点完看表单是否消失；一个有确认框就选「否」。
    全部失败时返回 False，由调用方决定是停下等人工，而不是换个方式"关掉"。
    有多个表单时只处理可以操作的那个（被禁用的点了也没用），成功与否按这个窗口句柄判断。
    """
    if form is None:
        return True
    close_stuck_overlays("放弃单据前")
    try:
        if not user32.IsWindowEnabled(form.handle):
            top = top_edit_form()
            if top is not None:
                form = top
    except Exception:
        pass
    handle = getattr(form, "handle", None)

    def gone():
        try:
            return not handle or not user32.IsWindow(handle) or not user32.IsWindowVisible(handle)
        except Exception:
            return find("VAT Purchase Edit Form") is None

    if gone():
        return True
    activate(form, maximize=True)
    time.sleep(0.5)
    for x, y in ((675, 994), (520, 935), (545, 870)):
        # 每次点之前确认表单还在、而且在前台：表单已经没了还按坐标点，会点在 ERP 主窗口上
        # （2026-11-24 实测打开了 VAT Purchase Detailed Register 页，后面 5 张全部开不了单）
        if gone():
            return True
        if user32.GetForegroundWindow() != handle:
            activate(form, maximize=True)
            if user32.GetForegroundWindow() != handle:
                log("[warn] 放弃单据：表单不在前台，不盲点 Back")
                return gone()
        click(x, y, 1.5)
        for _ in range(6):
            texts = drain_dialogs("放弃单据")
            for text in texts:
                low = text.lower()
                if any(k in low for k in ("sure", "confirm", "discard", "是否", "确认")):
                    # 有确认框：找"否/No/取消"按钮，绝不点"是"（那会保存）
                    for box in windows():
                        try:
                            if box.class_name() != "#32770":
                                continue
                            for child in box.descendants():
                                label = (child.window_text() or "").strip().lower()
                                if child.class_name() == "Button" and label in ("否", "no", "取消", "cancel"):
                                    child.click_input()
                                    time.sleep(0.5)
                                    break
                        except Exception:
                            continue
            if gone():
                return True
            time.sleep(0.4)
    # Back 之后表单要几秒才真正消失（R-? 清场注释：5~15s），再等一会儿
    for _ in range(20):
        if gone():
            return True
        time.sleep(0.5)
    return gone()


def discard_all_forms(max_forms=4):
    """一个一个放弃所有残留编辑表单（先关可以操作的那个），返回是否全部关掉。"""
    for _ in range(max_forms):
        form = top_edit_form()
        if form is None:
            return True
        if not discard_form(form):
            return False
    return top_edit_form() is None


def save_confirmed(texts) -> bool:
    """ERP 弹过「VAT Purchase Details updated / saved Successfully」才算真的保存。"""
    return any("vat purchase details" in str(t).lower() and "success" in str(t).lower() for t in texts or [])


def wait_saved(form, voucher_no="", texts=(), timeout=480, resend_after=(20, 60)) -> bool:
    """等保存完成：表单持续消失，或 ERP 明确提示保存成功。

    2026-12-03 通宵 75 张：Ctrl+S 发出后 ERP 一次提示都没有、表单也不关，等于没生效
    （之前同一版本 32 张每次都有提示并关表单）。明细一上传 ERP 就先建了凭证，
    所以「库里查得到」不能当保存成功的证据。没有提示就重发 Ctrl+S（同一张单重复更新无副作用）。
    """
    confirmed, confirmed_at = save_confirmed(texts), time.time()
    pending = list(resend_after)
    start, absent = time.time(), 0
    while time.time() - start < timeout:
        if find("VAT Purchase Edit Form") is None:
            absent += 1
            if absent >= 6:          # 连续约 2s 都看不到，才认定为真的关闭
                log(f"保存完成：表单已关闭（{voucher_no or '凭证号未读到'}）")
                # 只收掉弹窗；不再对表单发 Back——此时若它又出现，说明是新单据，退了会丢票
                drain_dialogs("保存完成后")
                return True
        else:
            absent = 0
            if confirmed:
                if time.time() - confirmed_at > 60:
                    log(f"保存完成：ERP 已提示更新成功，表单没自动关，点 Back 收掉（{voucher_no or '凭证号未读到'}）")
                    return bool(discard_form(form))
            elif pending and time.time() - start >= pending[0]:
                pending.pop(0)
                confirmed = save_confirmed(drain_dialogs("等待保存"))
                if not confirmed and find("VAT Purchase Edit Form") is not None:
                    log("[retry] ERP 没有提示保存成功、表单也没关，重新发送 Ctrl+S")
                    confirmed = save_confirmed(save_voucher(form, voucher_no))
                confirmed_at = time.time()
        time.sleep(0.3)
    log("[warn] 保存后表单未关闭：可能仍在写入，或保存失败")
    return False


def save_voucher(form, voucher_no=""):
    """保存凭证：优先 Ctrl+S。

    底部 Save & Close 按钮和 Back 一样点不到（属于主窗口工具栏），
    而键盘事件发给焦点窗口，实测可靠：空白单会弹
    "Cannot continue saving with errors, please clear the errors and continue."。
    失败时把 ERP 的拒绝原因抛出来，由批处理记账。
    """
    activate(form, maximize=True)
    time.sleep(0.6)
    keys.chord("ctrl", "s")
    time.sleep(2.0)
    texts = drain_dialogs("保存")
    for text in texts:
        low = text.lower()
        if "cannot continue saving" in low or "error" in low:
            raise RuntimeError(f"ERP 拒绝保存：{text[:90]}")
    log("第22步 已发送保存（Ctrl+S）")
    return texts


def safe_close(part):
    """关掉某个窗口；窗口已销毁 / 句柄失效都算成功，绝不因此中断本票。

    2026-11-19 实测：附件保存后 Document Viewer 有时会自己先销毁，
    find() 拿到的是失效句柄，activate 会抛 InvalidWindowHandle 把整票拖死。
    """
    win = find(part)
    if win is None:
        return True
    try:
        if not win32gui.IsWindow(win.handle):
            return True
    except Exception:
        return True
    try:
        activate(win, maximize=True)
    except Exception as exc:
        log(f"[warn] 切前台失败，直接关：{type(exc).__name__}")
    return close_form(win)


def read_voucher_no(form, tries: int = 3, wait: float = 3.0):
    """从表单控件里抓预分配凭证号（PUR-2026-019xxx）。

    凭证号在打开表单时就已预分配、保存前后不变，所以它只能当"指纹"，
    不能当保存成功证据——保存成功的判据是表单窗口消失。

    R-118（2026-12-07 实测 RIY-12963）：上传后 ERP 在后台刷新，读控件一次可能
    返回空，结果台账里凭证号是空的、改名也改不了。所以读不到就隔 3s 重读，最多 3 次。
    """
    for attempt in range(tries):
        for _r, text in edits(form):
            m = VOUCHER_RE.search(text or "")
            if m:
                return m.group(0)
        if attempt + 1 < tries:
            time.sleep(wait)
    return ""


def finish(result):
    """收尾：记一条 ticket_end，再把结果原样返回（本票有调用方必须知道的问题时附 warnings）。"""
    if _TICKET_WARNINGS:
        result["warnings"] = list(_TICKET_WARNINGS)
    if _PERF:
        log(f"[perf] 分段（含嵌套）：{perf_summary()}")
    stamp("ticket_end", voucher_no=result.get("voucher_no"),
          form_closed=result.get("form_closed"), dry_run=result.get("dry_run", False),
          warnings=result.get("warnings") or [])
    return result


def _as_date(value):
    """票面日期 → date。先按 ISO 直读，失败再走多格式解析。

    录入靠这个日期写 ERP 的 dd-MM-yyyy 日期框，格式认不出就必须当场报错，
    绝不能猜成当天（猜错的凭证日期比失败更难查）。
    """
    try:
        return dt.date.fromisoformat(str(value))
    except (TypeError, ValueError):
        pass
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from quickdice.erp.payload import parse_date
    return parse_date(value)


def enter(data, number, save=True):
    _TICKET_WARNINGS.clear()
    entry = data[number]
    from quickdice.erp.entrydata import thousands_artifact
    if thousands_artifact(number, entry.get("source_pdf")):
        # R-72 兜底：纯数字票号带千分位且文件名是不带逗号的号（「9,424」/ 9424 2026-10-22.pdf）。
        # 数据键不动，写进 ERP 的票号去掉逗号；文件名不能佐证时按票面原样录（用户 2026-11-25）
        log(f"[warn] 票号 {number} 带千分位，按 {str(number).replace(',', '')} 录入")
        number = str(number).strip().replace(",", "")
    inv_date = _as_date(entry["invoice_date"])
    # 五个日期分两类：凭证/供货日期可以按申报周期改，发票/生效/到期永远按票面。
    # 生成阶段已按「月报跨月 → 申报月 01 日」算好，这里优先读；
    # 旧数据没有这些字段时回退发票日期（2026-11-20 用户确认的规则）。
    voucher_date = _as_date(entry.get("voucher_date") or entry["invoice_date"])
    sup_date = _as_date(entry.get("supply_date") or entry["invoice_date"])
    eff_date = _as_date(entry.get("effective_date") or entry["invoice_date"])
    due_date = _as_date(entry.get("due_date") or entry["invoice_date"])

    code_in_data = str(entry.get("supplier_account") or "").strip()
    if code_in_data and not SUPPLIER_CODE_RE.match(code_in_data):
        # 2026-12-06：26-200-000151 的录入数据带着「01-Nov-2026」当供应商代码（台账被写坏），
        # 填进去后截图核对还会因票面日期正好是 01-Nov-2026 而误判通过。开单前就拦下，不占凭证号
        raise RuntimeError(f"录入数据里的供应商代码 {code_in_data!r} 不是 L 开头的代码，请先修 Suppliers.xlsx 再重新生成")
    _T0["at"] = dt.datetime.now()
    _T0["ticket"] = str(number)
    _PERF.clear()                        # R-101：分段计时按票统计
    STAGE["uploaded"] = False            # 点过 Upload 之后凭证号就被占用（ERP 规则），批处理据此决定能否重录
    stamp("ticket_start", number=str(number), supplier=entry.get("supplier_account", ""))

    _LAST["at"] = None
    global FORM_RELOAD
    FORM_RELOAD = False
    # R-98：上一张是否在本进程里上传并保存成功；先取出再清零，本票保存成功才重新置 True
    staging_trusted = _STAGING_CLEAN["ok"]
    _STAGING_CLEAN["ok"] = False
    log(f"## {number}")
    log(f"开始录入 {number}，供应商 {entry['supplier_account']}")
    warm_ocr_async()                     # 第 14 步核对 Stock Group 用，后台先加载（约 6s，只加载一次）

    # 上一张必须关干净再开下一张，否则会点到残留表单
    cleanup_leftovers(f"开始 {number} 前", raise_if_left=True)
    _GUARD.check("开始录入")

    # 2026-11-24 实测：ERP 刷新列表（尤其弹过「Error on Retrieving」后）会重建 Register 窗口，
    # 拿到的句柄随即失效 → 「窗口已经不存在」；下一张又在重建完成前找 → 「register window missing」。
    # 失效就重新找再切前台（最多 3 次），找的时候边等边清弹窗，最多等 60 秒。
    reg = None
    for attempt in range(3):
        deadline = time.time() + 60
        while time.time() < deadline:
            reg = find("VAT Purchase Register")
            if reg is not None:
                break
            clear_blockers("等 Register")
            time.sleep(1.0)
        if reg is None:
            raise RuntimeError("register window missing")
        try:
            activate(reg, maximize=True)
            break
        except RuntimeError as exc:
            if "不存在" not in str(exc) or attempt == 2:
                raise
            log(f"[retry] Register 窗口刚被 ERP 重建（旧句柄失效），重新查找（第 {attempt + 2} 次）")
            reg = None
            time.sleep(2.0)

    # 2026-11-24 实测：上一张保存后表单要过几秒才真正消失，原来这里「复用已打开的编辑表单」——
    # 拿到的是刚保存完、正在关闭的那张，随即消失报「窗口已经不存在」；万一没消失，还会把下一张写进已保存的凭证。
    # 绝不复用：先等它消失（最多 30s），还在就当残留用 Back 放弃，再开新单。
    for _ in range(60):
        if find("VAT Purchase Edit Form") is None:
            break
        time.sleep(0.5)
    else:
        log("[warn] 开新单前还有编辑表单没关，按残留放弃")
        if not discard_all_forms():
            raise RuntimeError("开新单前的残留编辑表单放弃不掉")
    # R-126（用户 2026-12-08）：补空白凭证——第 1 步不点 Add New，改由 batch_entry --fill-voucher 打开指定的空白凭证，
    # 后面 2~22 步照常。打开方法同检查应用（Register 搜索栏 → 右键 Edit Invoice），只在这个模式下用
    existing = OPEN_EXISTING_FORM() if callable(OPEN_EXISTING_FORM) else None
    if existing is not None:
        form = existing
        log("第1步 打开指定的空白凭证（补空白凭证模式，不点 Add New）")
    else:
        form = None
        for attempt in range(1, 4):
            # 2026-12-05 实测：ERP 闲置太久弹出「Close the application?」，挡住 Add New，88 张全部空转失败。
            # 每次点之前先确认 Add New 点得到（挡住就清障再查），点不到直接报原因，不白等 90 秒
            dismiss_close_app_confirm("开新单前", force=True)
            blocked = ensure_add_new_ready("开新单前", rounds=2, check_text=False)
            if blocked:
                raise RuntimeError(f"Add New 点不到：{blocked}")
            click(*ADD_NEW_POINT, 2.5)
            log("第1步 点击 Add New VAT Purchase Bill" + (f"（第 {attempt} 次）" if attempt > 1 else ""))
            handle_dialogs("新建")
            form = wait_for("VAT Purchase Edit Form", 90)
            time.sleep(1.5)                      # 异常框常在表单出现后几秒才弹
            handle_dialogs("新建后")
            if form is None:
                # 表单没打开：只有确实点掉了挡路的确认框才重点 Add New（不然可能是表单慢，重点会开出两张）
                if dismiss_close_app_confirm("表单没打开", force=True) and attempt < 3:
                    log("[retry] Add New 被「Close the application?」确认框挡住，已点 Cancel，重新点 Add New")
                    continue
                break
            if not FORM_RELOAD:
                break
            # 加载失败的单据：下拉全空、填什么都是错的，必须关掉重开
            log("[warn] 本单加载失败，关闭后重开")
            discard_form(form)                   # 放弃本单（WM_CLOSE 会被 ERP 当保存）
            time.sleep(2.0)
            drain_dialogs("重开清场")
            FORM_RELOAD = False
            form = None
        if FORM_RELOAD:
            raise RuntimeError("连续 3 次打开表单都遇到 .NET 加载异常，已放弃本票")
    if form is None:
        raise RuntimeError("edit form did not open")
    activate(form, maximize=True)
    # 表单刚出现时控件还没渲染完，网络慢（0.03 Mbps）时 2.5 秒不够，
    # 第一个字段写进去读回是空（2026-11-21 日志：发票号回读 ''）。
    time.sleep(6.0)
    log("第2步 编辑表单已打开")
    _GUARD.check("表头")

    # 用户 2026-11-23 指引：输入 Supplier Invoice No 后等弹窗（DBNull），不逐个回读干等。
    # 实测每张票首次回读都在 4s 内读不到、走二次写入，白花约 12s；回读挪到供应商代码之后统一做。
    set_field(form, 150, 174, number, "发票号", verify=False)
    log(f"第3步 Supplier Invoice No = {number}")
    # 三个日期按真实交互填；校验推迟到供应商代码填完之后
    date_plan = fill_header_dates(form, voucher_date, inv_date, sup_date)
    log(f"第4步 Voucher Date = {voucher_date:%d-%m-%Y}")
    log(f"第5步 Invoice Date = {inv_date:%d-%m-%Y}")
    log(f"第6步 Supply Date = {sup_date:%d-%m-%Y}")
    supplier = (entry.get("supplier_account") or "").strip()
    candidates = entry.get("supplier_candidates") or []
    # R-106（用户 2026-12-06）：老代码在 ERP 里选不上（L02373 实测：回车后不算选中、Ledger 打不开）→ 直接新建供应商。
    # 不用录入数据里的代码、不按 VAT 去台账找老代码；建成后把台账里该 VAT 的代码换成新代码
    force_new = bool(entry.get("force_new_supplier")) or str(number) in force_new_supplier_keys()
    if force_new:
        log(f"[info] 本票标了「强制新建供应商」：不用老代码 {supplier or '(空)'}，按票面新建")
        supplier, candidates = "", []
    if not supplier and len(candidates) >= 2:
        # 同一 VAT 多个台账：按详情完整度择优
        supplier = pick_complete_supplier(form, candidates, entry.get("invoice_no"))
    created = False
    name_clash = False
    ensure_form_usable("供应商前")
    if not supplier and not force_new:
        reused = lookup_reference_supplier(entry.get("supplier_vat"))
        if reused:
            supplier = reused
            entry["supplier_account"] = reused
            log(f"[info] 台账里已有同一 VAT 的供应商 {reused}（之前建过档），直接选用，不再新建")
    if not supplier:
        # 未登记供应商：按票面建档并直接保存
        existing = create_supplier(form, entry)
        created = True
        name_clash = bool(existing)
        if force_new and existing:
            # ERP 认为同名供应商已存在、又把老代码塞回来：新建不了，再录只会同样失败
            raise RuntimeError(f"强制新建供应商失败：ERP 说同名供应商已存在（{existing}），无法新建，需人工在 ERP 里处理")
        supplier = existing or read_supplier_code(form)
        # 2026-11-25 实测 261602091：建档已保存，但代码框当下读不到 → 本票失败。慢网络下回填要几秒，轮询 20 秒
        for _ in range(10):
            if supplier:
                break
            time.sleep(2.0)
            drain_dialogs("等供应商代码回填")
            supplier = read_supplier_code(form)
        if not supplier:
            raise RuntimeError("供应商建档后未回填代码，无法继续")
        log(f"新建供应商代码 = {supplier}")
        append_reference_supplier(entry, supplier, replace=force_new)
        if force_new:
            entry["supplier_account"] = supplier
            entry["force_new_supplier"] = False        # 本票重录时不再二次新建
            drop_force_new_supplier(number)
        # 同一批里同一 VAT 的其他票：直接用这个新代码，不再重复建档（2026-11-24 实测 Msma Trading 被建第二次，ERP 拒绝保存）
        vat_key = re.sub(r"\D", "", str(entry.get("supplier_vat") or ""))
        if vat_key:
            for other_key, other in (data or {}).items():
                if other is entry or str(other.get("supplier_account") or "").strip():
                    continue
                if re.sub(r"\D", "", str(other.get("supplier_vat") or "")) == vat_key:
                    other["supplier_account"] = supplier
                    log(f"[info] {other_key} 同一供应商（VAT {vat_key}），改用新建的代码 {supplier}")
    set_field(form, 660, 114, supplier, "供应商代码")
    log(f"第7步 Supplier Code = {supplier}")
    # Supplier Code 是 DevExpress GridLookUpEdit：粘贴文本只是填了搜索串，
    # ERP 仍认为「未选择供应商」，后面开 Ledger 会超时、Back 时会弹
    # "Please select the Supplier to edit"（2026-11-21 实测）。
    # 回车确认当前匹配项，让它真正落地。
    keys.tap("enter", 0.4)
    time.sleep(1.0)
    handle_dialogs("供应商代码后")
    # R-98 提速（用户 2026-12-06）：发票号、三个日期只核对一次——交给下面切页签前的截图核对
    # （verify_purchase_details，缺就逐字补写）。原来这里先 UIA 逐个回读一遍，昨晚 64 张有 30 张
    # 回读是空、补写又花 30s，和截图核对查的是同一件事。OCR 不可用时才退回逐个回读。
    if _ocr_engine() is None:
        check_field(form, 150, 174, number, "发票号")
        verify_header_dates(form, date_plan)
    # 打开该供应商台账核对：票面有、台账缺的字段补上（只补空值，不覆盖）
    if not created:
        if supplier in _SUPPLIER_SYNCED:
            # R-98：同一供应商本批已核对过（如 2026-0036x 连着 4 张），不再每张都开 Ledger Account（每次 15~75s）
            log(f"[info] 供应商 {supplier} 本批已核对过台账，跳过")
        else:
            sync_supplier_fields(form, entry)
            _SUPPLIER_SYNCED.add(supplier)
            log("供应商台账核对完成")
    elif name_clash:
        # R-76（用户 2026-11-25 补充）：ERP 说同名已存在 → 先比 VAT；不同就打开老供应商，用新票数据替换
        sync_supplier_fields(form, entry, replace_if_vat_differs=True)
        log("同名老供应商核对完成")

    _GUARD.check("Other Details")
    ensure_form_usable("Other Details 前")
    # 用户 2026-11-24：切 Other Details 之前截图看 Purchase Details 是否填对、填齐
    verify_purchase_details(form, number, supplier, date_plan)
    activate(form, maximize=True)
    if not select_form_tab(form, "Other Details"):
        raise RuntimeError("切换到 Other Details 页签失败")
    log("第8步 切换到 Other Details")
    # Other Details 的掩码是 dd-MMM-yyyy（英文月份缩写），和表头的 dd-MM-yyyy 不同：
    # 粘贴数字月会被 mask 拒掉，回读永远是当天（2026-11-21 实测）。这里直接粘 dd-MMM。
    # 用户 2026-11-23 指引：这四个字段基本不用等。连续写完，再统一回读核对（不对就补写），
    # 省掉每个字段 4~6s 的「写一个读一个」。原来科目/成本中心回读带名称、永远不等于代码，每个都白等满 4s。
    # 2026-11-24 实测回退：四个字段连续写、最后统一回读（R-58 提速）在真机上失败——
    # 生效日期没写进去、补写也不生效（Delta-DEMO-INV-09：写 20-Oct-2026 读到 24-Nov-2026）。
    # 推断：远程 ERP 处理按键慢，剪贴板被下一个字段覆盖；科目/成本中心回车后的下拉还占着焦点。
    # 恢复原来实测可靠的「写一个、核对一个」，只把科目 / 成本中心的回读改为包含代码即可（不再白等满 4s）。
    # R-100（用户 2026-12-06 提速）：两个日期照原节奏写（粘贴后等满 1s、清弹窗），但不逐个 UIA 回读——
    # 12-05 夜 68 张里生效日期只补写过 1 次、到期日期 0 次，每个回读却要 ~9s。四个字段写完后截图按位置核对，
    # 认不出再走逐个回读补写。科目 / 成本中心回车后要查库，回读兼做「等 ERP 处理完」，照旧逐个核对。
    eff_text = eff_date.strftime("%d-%b-%Y")
    due_text = due_date.strftime("%d-%b-%Y")
    set_date(form, 170, 111, eff_text, eff_text, "生效日期", verify=False)
    time.sleep(0.7)                      # verify=False 只等 0.3s，补足到原来写完后的 1s
    log(f"第9步 Effective Date = {eff_date:%d-%b-%Y}（四个字段写完后截图核对）")
    set_date(form, 420, 111, due_text, due_text, "到期日期", verify=False)
    time.sleep(0.7)
    log(f"第10步 Due Date = {due_date:%d-%b-%Y}（四个字段写完后截图核对）")
    set_field(form, 900, 111, entry["purchase_account"], "采购科目", enter=True, strict=False)
    log(f"第11步 Purchase Account = {entry['purchase_account']}")
    if entry.get("skip_cost_center"):
        # 申报参数取消了「录票时选择 Cost Center Account」（用户 2026-11-24）：整步跳过
        log("第12步 Cost Center：按申报参数不选，跳过")
    else:
        set_field(form, 900, 174, entry["cost_center"], "成本中心", enter=True, strict=False)
        log(f"第12步 Cost Center = {entry['cost_center']}")
    handle_dialogs("Other Details")
    verify_other_dates(form, [(170, 111, eff_text, "生效日期"), (420, 111, due_text, "到期日期")])

    _GUARD.check("明细上传")
    ensure_form_usable("上传明细前")          # 上传之后凭证号就被占用了，必须在这之前发现
    inv = open_inventory(form)

    group = entry["lines"][0]["stock_group"]
    # set_group 可能把 Goods 换成 Material（ERP 里 Goods 上传无响应），
    # 用返回值更新，日志和后续步骤才不会还写着 Goods。
    # 用户 2026-11-24：选完 Stock Group 先不核对，等明细粘贴上去后再一次性核对（见第 15 步之后）
    group = set_group(inv, group, verify=False)
    entry["lines"][0]["stock_group"] = group
    log(f"第14步 Stock Group = {group}（粘贴明细后再核对）")

    rows = []
    for index, line in enumerate(entry["lines"], 1):
        # 17 列契约（Excel-Template/Copy From This）：
        # SlNo Code Description UoM UnitPrice PlanNo Manufacturer DeliveryPeriod Remarks
        # Unit Size PartNo Brand Color Dimension Thickness QtyRequested
        # 第 4 列 GSUoM 必须是 Byte 数字；第 10 列 Unit 放单位文本，
        # 表单里的 UnitRateMethod 靠它带出来，缺了就空白。
        uom = int(line.get("uom") or 1)
        desc, unit = upload_text(line)
        rows.append("\t".join([str(index), line["code"], desc,
                               str(uom), str(line["unit_price"]),
                               "", "", "", "",
                               unit, "", "", "", "", "", "",
                               str(float(line["quantity"]))]))
    tsv = "\r\n".join(rows)

    # R-98 提速：上一张在本进程里刚上传并保存成功 → ERP 已自动清空暂存表（R-69：只有成功上传才会清），
    # 不必再清、再截图查残留（每张约 10s）。批次第一张、上一张失败过，照旧清 + 查。
    residue = ""
    if staging_trusted:
        log("[info] 上一张已上传并保存成功，暂存表必为空，跳过清空与残留截图检查")
    else:
        # 暂存表跨票不清空（关窗口也保留），残留行会让粘贴报 SlNo 重复，先清空
        clear_staging(inv)
        # 2026-11-24 实测 INV-003884：上一张（INV-26-1-000190）的明细没进凭证、留在暂存表里，
        # 这一张粘贴后连残留一起上传，凭证 PUR-2026-020016 多出十几行。粘贴前截图看暂存表必须是空的
        activate(inv, maximize=True)
        time.sleep(0.6)
        residue = staging_residue_text()
    if residue:
        shot = ""
        try:
            from PIL import ImageGrab
            shot = str(OUTPUT_DIR / "screens" / f"{dt.datetime.now():%Y%m%d-%H%M%S}-staging-residue.png")
            Path(shot).parent.mkdir(parents=True, exist_ok=True)
            ImageGrab.grab().save(shot)
        except Exception:
            pass
        raise StagingResidue(f"Inventory 暂存表里有残留明细（{residue[:60]}…），未粘贴、未上传；"
                             f"整批停下，请人工清掉残留后再录。截图：{shot}")
    paste(tsv)
    activate(inv, maximize=True)
    time.sleep(0.6)
    click(150, 980, 1.8)
    log(f"第15步 Paste from Excel，{len(entry['lines'])} 行")
    conflicts = drain_dialogs("粘贴")
    skip_upload = False
    if any(("SlNo" in t) or ("唯一的" in t) for t in conflicts):
        # SlNo 唯一约束冲突（用户 2026-11-20 定的两种可能）：
        #   情况 1：上次 Stock Group 选了无效项，录票没保存成功，残留行不是本票的
        #           → 按启用组重传本票真实明细；
        #   情况 2：本票多按了一次上传，暂存表里已经是本票内容
        #           → 不重复上传，直接确定。
        log("[SlNo] 检测到唯一约束冲突，先判断这批明细是不是本票的")
        current = read_form_lines(form)
        same = False
        if current is None:
            log("[SlNo] 读不到凭证明细，按情况 1 处理")
        else:
            problems = compare_lines(current, entry["lines"])
            same = not problems
            log(f"[SlNo] 凭证明细 {len(current)} 行，"
                f"{'与本票一致（情况 2）' if same else '与本票不一致（情况 1）'}")
            if problems:
                log(f"[SlNo] 差异：{'；'.join(problems[:3])}")
        if same:
            log("[SlNo] 情况 2：明细已是本票内容，跳过 Upload，直接保存")
            skip_upload = True
        else:
            log("[SlNo] 情况 1：删除凭证明细，按启用组重新粘贴上传")
            if not close_inventory(inv):
                log("[warn] Inventory 关不掉，仍继续尝试删除凭证明细")
            delete_all_line_items(form)
            inv = open_inventory(form)
            if inv is None:
                raise RuntimeError("SlNo 重传时 Inventory 未打开")
            set_group(inv, group)
            clear_staging(inv)
            paste(tsv)
            activate(inv, maximize=True)
            time.sleep(0.6)
            click(150, 980, 1.8)
            drain_dialogs("SlNo 重传")

    if not save:
        # --no-save 绝不能走到 Upload。ERP 的保存机制（用户 2026-11-19 确认）：
        # 填了供应商 + 上传了明细之后，无论怎么退出都会把单据存下来；只有空票
        # 才不留痕。所以演练到「明细粘贴完成」为止——能验证字段与供应商核对，
        # 又不会往 Register 里塞草稿。
        voucher_no = read_voucher_no(form) or ""
        log(f"[演练] --no-save：明细已粘贴（凭证号 {voucher_no or '未读取'}），跳过 Upload")
        log("       上传后无论怎么退出 ERP 都会保存一张草稿，所以演练到此为止")
        if not discard_form(form):
            raise NeedsHumanReview("演练单据无法放弃，请手工点 Back 退出")
        time.sleep(1.0)
        cleanup_leftovers("演练结束")
        return finish({"voucher_no": voucher_no, "form_closed": True,
                       "dry_run": True, "stopped_at": "before_upload"})

    _GUARD.check("上传前")
    if not skip_upload:
        # 明细已粘贴（粘贴冲突已在上面处理）：上传前一次性核对 Stock Group，不对就重选，确认无误再上传
        confirm_group(inv, group)
        log("[info] 上传前核对：明细已粘贴、Stock Group 正确")
    upload_unconfirmed = False
    if skip_upload:
        log("第16步 明细已是本票内容（SlNo 情况 2），跳过 Upload")
        if not close_inventory(inv):
            log("[warn] 跳过上传后 Inventory 未能关闭，继续走保存")
    else:
        if not open_menu((277, 980), "WindowsForms10.Window.20808", 4, 4, 3.0):
            raise RuntimeError("Upload Items 菜单未弹出")
        STAGE["uploaded"] = True
        log("第16步 Upload Items → Upload Items to VAT Purchase Voucher")
        ok, _seen = wait_upload_result("上传凭证", seconds=60)
        if not ok:
            # 用户 2026-11-23 规定：ERP 规则是点了 Upload 这张凭证就已被使用并自动保存，
            # 判失败放弃只会留下空票。网络错误 / 上传失败弹窗常常是假失败：
            # 点掉弹窗 → 回到表单 → 读明细核实，传进去了就继续，没传进去就重传一次。
            upload_unconfirmed = True
            log("第16步 未见上传成功弹窗：清掉弹窗、回到表单后读明细核实（不直接判失败）")
            upload_evidence("上传未确认")
            clear_blockers("上传未确认")
        # 上传成功后会弹成功框并自动关闭 Inventory 返回主界面，无需再点 Back。
        for _ in range(60):
            if find("Inventory List to Upload") is None:
                break
            time.sleep(0.3)
        else:
            clear_blockers("关 Inventory 前")
            upload_evidence("Inventory 关不掉")
            if not close_inventory(inv):
                raise RuntimeError("Inventory 窗口无法关闭，后续保存必被阻塞")

    log("第17步 返回表单")

    # 上传后 ERP 会刷新一次 Register 列表，偶尔弹
    # "Error on Retrieving VAT Purchase Register." 并卡住表单返回（实测阻塞 >25s）。
    # 边等边清弹窗，不要干等一个长超时。
    form = None
    for attempt in range(3):
        form = wait_for("VAT Purchase Edit Form", 12)
        if form is not None:
            break
        clear_blockers("返回表单")
    if form is None:
        raise RuntimeError("form missing after inventory")
    clear_blockers("返回表单", form)
    activate(form, maximize=True)

    if upload_unconfirmed:
        want_n = len(entry["lines"])
        rows_now = read_lines_by_ai(form, entry.get("invoice_no") or "", expected=want_n)
        if rows_now is None:
            log("[info] 上传未确认：这会儿读不到明细，留到第21步之后统一核对（没传进去会在那里重传）")
        elif not rows_now:
            log("[retry] 上传未确认且凭证明细为空 = 确实没传进去，按原 Code 重新上传一次")
            form = rebuild_lines(form, entry, attempt=1, variant=False, clear_voucher=False) or form
        elif len(rows_now) == want_n or (want_n > LINES_PER_SCREEN and len(rows_now) == LINES_PER_SCREEN):
            log(f"[info] 上传弹窗报错但明细已在凭证里（读到 {len(rows_now)} 行），按成功继续")
        else:
            log(f"[warn] 上传未确认：凭证明细 {len(rows_now)} 行 ≠ 票面 {want_n} 行，留到第21步之后核对重建")

    # 明细校验推迟到附件传完之后再做：上传后 ERP 要在后台刷新凭证与 Register 列表，
    # 这几十秒内 UIA 请求全部排队，30s 也读不到（2026-11-19 实测 4 轮重试全超时）。
    # 附件走完 ERP 已经空闲十几秒，那时读只要 2~3s。
    log("[info] 明细校验推迟到第21步之后（上传后 ERP 在后台刷新，这会儿读必然超时）")

    # 底部工具栏的坐标点击在这台机器上时灵时不灵，点之前必须确认表单在前台，
    # 否则点击落到别的窗口上（2026-11-19 实测：没 activate 时附件对话框根本不出来）。
    _GUARD.check("附件")
    activate(form, maximize=True)
    time.sleep(0.6)
    # 2026-12-03 实测：慢网络下 Attach 菜单几秒后才弹，原来固定等 1.2s 盲点 (1100,890) 落空，
    # 1084 / 21559 / 100005310 都「PDF 文件对话框未出现」。改用 open_menu 轮询等菜单再点第 1 项 Attachments（共 2 项，第 2 项绝不点）
    if not open_menu((1163, 986), "WindowsForms10.Window.20808", 1, 2, 1.0):
        log("[warn] Attach 菜单 6s 未弹出")
    log("第18步 Attach → Attachments")

    # 文件对话框的标题和控件 ID 都是已知的，直接定位即可。
    # 原实现是「40 次轮询 × 遍历所有窗口 × 遍历每个窗口所有子控件」，单这一步就要 8s+。
    pdf = entry["source_pdf"]

    def find_file_dialog():
        for w in windows():
            try:
                if w.class_name() != "#32770":
                    continue
            except Exception:
                continue
            for child in w.descendants():
                try:
                    if child.class_name() == "Edit" and child.control_id() == 1148:
                        return w
                except Exception:
                    continue
        return None

    dialog = find_file_dialog()
    if dialog is None:
        # 打开后已经存在一张 PDF = 上次附件没保存成功，点 Attach PDF 重开文件框
        viewer = find("Document Viewer")
        if viewer is not None:
            log("[warn] 表单已存在附件（上次可能未保存成功），点 Attach PDF 重新上传")
            click_attach_pdf()
    # ERP 偶尔会吃掉 Attach 点击（2026-11-21 实测超时）。2026-11-23 实测 000100：
    # 旧的补点只在 Document Viewer 已打开时才有效（找 Attach PDF 按钮），Viewer 没开就什么也没做，
    # 60 秒后判失败、留下空票。用户规定：点了没反应先查后台有没有没关的小弹窗，点掉再回来继续。
    deadline = time.time() + 90
    next_retry = time.time() + 10
    viewer_seen = None
    retries = 0
    while dialog is None and time.time() < deadline:
        dialog = find_file_dialog()
        if dialog is None and viewer_seen is None and find("Document Viewer") is not None:
            # 用户规定（2026-11-24 重申）：进了 Document Viewer 却没看到「Please select the PDF Document to Attach」
            # 选文件框，就点 Attach PDF 把它唤出来——3 秒后就点，不干等 10 秒
            viewer_seen = time.time()
            next_retry = min(next_retry, viewer_seen + 3)
        if dialog is None and retries < 4 and time.time() >= next_retry:
            retries += 1
            n = clear_blockers("附件", form)
            if find("Document Viewer") is not None:
                log(f"[retry] Document Viewer 已开、没有选文件框，点 Attach PDF 唤出（第 {retries} 次）")
                if not click_attach_pdf():
                    log("[warn] Document Viewer 里找不到 Attach PDF 按钮")
            elif find("Document Viewer") is None:
                log(f"[retry] 文件框未出现（清掉 {n} 个弹窗），回表单重点 Attach → Attachments（第 {retries} 次）")
                activate(form, maximize=True)
                time.sleep(0.6)
                # 2026-12-03 实测：慢网络下 Attach 菜单几秒后才弹，原来固定等 1.2s 盲点 (1100,890) 落空，
                # 1084 / 21559 / 100005310 都「PDF 文件对话框未出现」。改用 open_menu 轮询等菜单再点第 1 项 Attachments（共 2 项，第 2 项绝不点）
                if not open_menu((1163, 986), "WindowsForms10.Window.20808", 1, 2, 1.0):
                    log("[warn] Attach 菜单 6s 未弹出")
            next_retry = time.time() + 15
        if dialog is None:
            time.sleep(0.4)
    if dialog is None:
        raise RuntimeError("PDF 文件对话框未出现（已清弹窗并重点 3 次）")

    edit = button = None
    for child in dialog.descendants():
        try:
            if child.class_name() == "Edit" and child.control_id() == 1148:
                edit = child
            if child.class_name() == "Button" and child.control_id() == 1:
                button = child
        except Exception:
            continue
    if edit is None or button is None:
        raise RuntimeError("文件对话框控件缺失（1148 / 1）")
    # 2026-12-09 实测 330190 / INV.SWR_26_R1000822：慢网络下选文件框已弹出但还是一片空白（没画完），
    # 粘贴落空、3 秒读回为空就判失败——此时明细已上传、凭证号已占，留下半截凭证。
    # 改为读回为空时等框画完再粘贴，共 3 次（等 3s / 6s / 10s），仍为空才判失败。
    written = ""
    for attempt, wait in enumerate((3.0, 6.0, 10.0), 1):
        if attempt > 1:
            if not win32gui.IsWindow(getattr(edit, "handle", 0) or 0):
                break
            log(f"[retry] 文件名框读回为空，选文件框可能还没画完，等一下再粘贴（第 {attempt}/3 次）")
            time.sleep(2.0)
        try:
            edit.set_focus()
        except Exception:
            pass
        time.sleep(0.3)
        if attempt > 1:
            keys.chord("ctrl", "a", pause=0.15)   # 上一次粘贴若迟到生效，全选后覆盖，避免路径接成两段
        paste(pdf)
        keys.chord("ctrl", "v", pause=0.2)
        deadline = time.time() + wait
        while time.time() < deadline:
            try:
                written = edit.window_text()
            except Exception:
                written = ""
            if written.strip():
                break
            time.sleep(0.2)
        if written.strip():
            break
    if not written.strip():
        raise RuntimeError("文件名框为空，附件未定位（已等框画完重粘 3 次）")
    log(f"第19步 文件名(N) = ...{written[-42:]}")
    try:
        # 粘贴后系统可能已自动确认并关闭对话框，此时 click_input 会抛
        # InvalidWindowHandle；先验窗口有效性，失效则用回车兜底。
        handle = getattr(button, "handle", 0)
        if handle and win32gui.IsWindow(handle):
            button.click_input()
        else:
            log("[warn] 文件对话框已关闭，改用回车确认")
            keys.tap("enter", 0.6)
    except Exception as exc:
        log(f"[warn] 点击打开失败（{type(exc).__name__}），改用回车")
        keys.tap("enter", 0.6)
    time.sleep(0.5)

    viewer = wait_for("Document Viewer", 60)
    if viewer is None:
        raise RuntimeError("Document Viewer 未打开")
    activate(viewer, maximize=True)
    click(*VIEWER_SAVE_DOCUMENT, 1.5)
    log("第20步 Document Viewer → Save Document")
    # R-51（2026-11-22 用户规定）：点 Save Document → 3 秒后把鼠标停到 Close 上（只停不点）→
    # 等「保存成功」弹窗出现并点掉 → Close 变黄（= 可以点）→ 点 Close，ERP 自动回到表单。
    # 不在后台关 Viewer / 切回表单，也不停下等人工。弹窗九成以上会出现；偶尔 ERP bug 不弹，就以变黄为准。
    time.sleep(3.0)
    keys.move(*VIEWER_CLOSE, 0.2)
    saved = False
    deadline = time.time() + 300.0                    # 慢网络保存可达数分钟（CLAUDE.md §3.5）
    while time.time() < deadline:
        if restore_minimized("Document Viewer"):      # 自动缩小后成功弹窗被一起隐藏（R-70）
            keys.move(*VIEWER_CLOSE, 0.2)
        texts = drain_dialogs("附件")
        if any(("success" in t.lower()) or ("saved" in t.lower()) or ("بنجاح" in t) for t in texts):
            saved = True
            log("第20步 附件保存成功弹窗已点掉")
            break
        if texts:
            log(f"[warn] 附件保存期间出现其他弹窗：{[t[:40] for t in texts]}")
        _hover(*VIEWER_CLOSE)                         # 鼠标一直停在 Close 上
        if _close_is_yellow():
            log("[warn] 未见保存成功弹窗，但 Close 已变黄（ERP 偶发不弹窗），按已保存处理")
            saved = True
            break
        time.sleep(0.5)
    if not _wait_hover_yellow(*VIEWER_CLOSE, seconds=120):
        log("[warn] Close 一直没变黄，仍点击 Close 返回表单（不在后台切换）")
    if not saved:
        log("[warn] 附件 300 秒内既没成功弹窗也没变黄，附件是否入库待保存后核对")
    click(*VIEWER_CLOSE, 1.5)                          # 真实点击 Close，ERP 自动回到表单
    for _ in range(120):
        if find("Document Viewer") is None:
            break
        time.sleep(0.25)
    log("第21步 点击 Close 返回表单" + ("" if find("Document Viewer") is None else "（Viewer 仍在，等待中）"))
    drain_dialogs("附件窗口")

    form = None
    for _ in range(200):
        if find("Document Viewer") is None:
            form = find("VAT Purchase Edit Form")
            if form is not None:
                break
        time.sleep(0.3)
    if form is None:
        raise RuntimeError("form missing before save")
    # 点 Close 后 ERP 自己回到表单；只有表单确实不在前台时才激活（不做后台切换）
    try:
        if user32.GetForegroundWindow() != form.handle:
            activate(form, maximize=True)
    except Exception:
        activate(form, maximize=True)

    # ---- 明细校验（推迟到这里：附件已传完，ERP 空闲，UIA 读得动）----
    want = len(entry["lines"])
    # 实测 4/4 全部超时 60 秒：第 21 步（附件保存）之后 ERP 一直在后台刷新，
    # UIA 读明细根本读不动，等 60 秒纯浪费（2026-11-21 用户确认改法：
    # 跟供应商详情补空一样，直接交给 AI 看图）。
    rows = read_lines_by_ai(form, number, expected=want)
    if rows is None and want <= LINES_PER_SCREEN:
        log("[warn] AI 读明细失败，改用本机识别读明细")
        rows = read_lines_by_ocr(form, entry)
    if rows is None and want <= LINES_PER_SCREEN:
        log("[warn] AI 读明细失败，回退 UIA 再试一次")
        rows = read_form_lines(form)
    got = len(rows) if rows else -1
    if (got > 0 and got < want and want > LINES_PER_SCREEN and got > LINES_PER_SCREEN
            and not upload_unconfirmed):
        # R-82：多屏长票、ERP 已弹上传成功框，但分段读图只读到一部分（2026-11-25 实测 26050970：196 行只读到 149）：
        # ERP 一次上传整张表，不会只传一半；按「行数不符」去重建会先清空再重传，清空没确认就卡住。不重建，交人工抽查
        voucher = read_voucher_no(form) or ""
        raise NeedsHumanReview(
            f"上传已成功，但分段读图只读到 {got}/{want} 行，无法逐行核对，未重建"
            f"（凭证号 {voucher or '未读到'}），请人工核对明细行数")
    if got > 0 and got != want and want > LINES_PER_SCREEN and got == LINES_PER_SCREEN:
        # 正好读到一屏、票面又多于一屏：多半是只读到可见部分，不是上传不全。
        # 2026-11-22 实测：这种情况下去「重建」会重复上传（000101：59 行变 118 行）。停下等人工。
        voucher = read_voucher_no(form) or ""
        raise NeedsHumanReview(
            f"明细只读到一屏 {got} 行（票面 {want} 行），无法确认是否传全，已停止、未重传"
            f"（凭证号 {voucher or '未读到'}），请人工核对明细行数")
    if got > 0 and got != want:
        # 行数不符＝上传进去的是残留行，按原 Code 重传一次
        log(f"[warn] 凭证明细 {got} 行 ≠ 票面 {want} 行，按原 Code 重传")
        form = rebuild_lines(form, entry, attempt=1, variant=False) or form
        rows = ((read_form_lines(form) if want <= LINES_PER_SCREEN else None)
                or read_lines_by_ai(form, number, expected=want))
    if rows is None and grid_really_empty("第22步前"):
        # R-96（用户 2026-12-05）：ERP 有 bug，偶尔弹「上传成功」其实没传进去，明细表一片空白。
        # 这不是「读不到」，是「没传上」：交给 verify_uploaded_lines 重新上传，直到传进去为止，
        # 不许因此整批停下，也不许跳过本票（6100041468 实测：AI/本机识别/UIA 都读到 0 行 → 原来整批暂停）
        log("[warn] 明细表一片空白：ERP 报了上传成功但没传进去，重新上传")
        rows = []
    if rows is None:
        # UIA 和 AI 都读不到：绝不带着未核对的明细保存。
        # 2026-11-20 用户现场看到 019869 的 Description 被物料主档替换成
        # Construction，程序却因为超时跳过核对直接存了。
        voucher = read_voucher_no(form) or ""
        raise NeedsHumanReview(
            f"明细读不到（UIA 与 AI 均失败），无法核对 Code/Description，已停止保存"
            f"（凭证号 {voucher or '未读到'}）。请确认 ERP 空闲后重试本票。")
    _VERIFIED_ROWS.clear()
    form, ok, detail = verify_uploaded_lines(form, entry, rows=rows)
    if ok and not rows:
        rows = list(_VERIFIED_ROWS) or rows   # R-96 重传过：用重传后读到的明细做金额勾稽
    if not ok and _DESC_ONLY_ROWS:
        # R-104：只有描述被 ERP 物料主档换掉 → 照样保存，结果里标需核对
        log(f"[warn] 明细描述被 ERP 换掉，重建 3 轮仍如此：照样保存，标「需核对」（{detail[:80]}）")
        _TICKET_WARNINGS.append(f"需核对：明细描述被 ERP 物料主档替换，已照样保存，请在检查环节改正（{detail[:80]}）")
        rows = list(_DESC_ONLY_ROWS)
        ok = True
    if not ok:
        # 3 轮都救不回来：跳过本票，不卡整批。号已消耗，记在异常里给批处理落账。
        voucher = read_voucher_no(form) or ""
        mark_invoice_failed(entry, "明细无法上传")
        raise SkipInvoice(f"明细无法上传：{detail[:80]}", voucher_no=voucher)

    # 金额勾稽（A4）：R-17 允许日期回读为空时继续，原注释说"保存后金额勾稽会兜底"，
    # 但链路里其实没有这一步。这里补上：不一致不阻断保存（AI 读数字可能有误，
    # 阻断会让整批停下），但打 [error] 并交给调用方写进 BATCH-RUN 的 warnings。
    amount_status, amount_text = check_line_amounts(rows, entry)
    if amount_status == "mismatch":
        log(f"[error] 金额勾稽不一致：{amount_text}，保存后请人工核对该凭证")
        _TICKET_WARNINGS.append(f"金额勾稽不一致：{amount_text}")
    elif amount_status == "unknown":
        log(f"[warn] 金额勾稽未做：{amount_text}")
    else:
        log(f"[info] 金额勾稽通过：{amount_text}")

    voucher_no = read_voucher_no(form)
    if voucher_no:
        log(f"第22步 预分配凭证号 {voucher_no}（保存前后不变，仅作指纹）")
    if not save:
        log("[演练] --no-save 生效：不保存，用 Back 放弃本张（WM_CLOSE 会被 ERP 当保存）")
        if not discard_form(form):
            # 放弃失败就停在这里等人工：换个方式关它只会把单据存进 ERP
            raise NeedsHumanReview(
                f"演练单据无法放弃，请在 ERP 里手工点 Back 退出（凭证号 {voucher_no or '未读到'}）")
        time.sleep(1.0)
        cleanup_leftovers("演练结束")
        return finish({"voucher_no": voucher_no, "form_closed": True, "dry_run": True})
    _GUARD.check("保存前")
    # 保存成功的判据：表单窗口**持续**消失，或 ERP 提示更新成功。凭证号是预分配的，保存前后不变，不能当证据。
    # ERP 保存期间会短暂隐藏窗口，只看一眼会把「还在写」误判成「已保存」，
    # 紧接着的 cleanup 再用 Back 一退，等于把没保存的凭证丢掉（实测 2026-00180 踩过）。
    # 网络慢时保存要 6 分钟以上，给足 480s。
    texts = save_voucher(form, voucher_no)
    closed = wait_saved(form, voucher_no, texts)
    _STAGING_CLEAN["ok"] = bool(closed) and not skip_upload
    return finish({"voucher_no": voucher_no, "form_closed": closed})


# R-101 分段计时（用户 2026-12-06 提速第三批：先量清楚再改）。只记耗时、不改任何动作。
# 每张票结束时打一行「[perf] 分段」：函数名 次数/累计秒（含嵌套调用，按累计排序取前 12）。
_PERF: dict = {}
_PERF_NAMES = ("handle_dialogs", "drain_dialogs", "activate", "focus_edit_at", "read_near", "read_date",
               "wait_for", "cleanup_leftovers", "ensure_add_new_ready", "dismiss_close_app_confirm",
               "dismiss_exception_dialogs", "ensure_form_usable", "set_field", "set_date",
               "verify_purchase_details", "verify_other_dates", "sync_supplier_fields", "select_form_tab",
               "open_menu", "read_lines_by_ai", "clear_staging", "staging_residue_text", "edits",
               "_close_confirm_on_screen", "_header_tokens")


def _timed(name, fn):
    import functools

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        t0 = time.time()
        try:
            return fn(*args, **kwargs)
        finally:
            rec = _PERF.setdefault(name, [0, 0.0])
            rec[0] += 1
            rec[1] += time.time() - t0
    setattr(wrapper, "_perf_wrapped", True)
    return wrapper


def perf_summary(top=12) -> str:
    items = sorted(_PERF.items(), key=lambda kv: -kv[1][1])[:top]
    return "；".join(f"{k} {n}次/{s:.1f}s" for k, (n, s) in items)


for _name in _PERF_NAMES:
    _fn = globals().get(_name)
    if callable(_fn) and not getattr(_fn, "_perf_wrapped", False):
        globals()[_name] = _timed(_name, _fn)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--invoice", required=True)
    args = parser.parse_args()
    data = json.loads(DATA.read_text(encoding="utf-8"))
    enter(data, args.invoice)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""全自动流程的告警出口：判级 → 去重 → 声音 + 托盘通知 + 远程队列。

为什么这么设计（用户 2026-11-20 明确的要求与约束）：

1. 流程是全自动的，使用者不一定坐在电脑前，所以光有界面提示不够。
   分三档：
     INFO   —— 流程正常完成之类，轻提示，不打扰
     WARN   —— 单张失败、可批量处理的异常，响一次 + 托盘通知
     URGENT —— 需要人立刻介入（识别不可靠、流程卡住、按规则暂停），
               响 + 托盘通知 + 写远程队列
2. 远程走 Agent Mail，但 Agent Mail 是 MCP 工具，应用进程里调不到。
   所以这里只**写 JSONL 队列**（data/alerts/pending.jsonl），由外部定时任务
   读取并投递。应用不持有任何邮件凭据，也不需要联网。
3. 夜间不静音。用户明确说"照常就行，不怕扰民"，所以不做时段判断。
4. 声音用系统自带 WAV，不额外带音频资源。
5. 去重与升级：同一个 key 5 分钟内不重复响（否则 7 张票同时失败会连响 7 次，
   使用者第一反应就是关声音，功能就废了）；5 分钟仍未 resolve 会再响一次，
   30 分钟仍未处理才写远程，避免把"刚失败正在重试"误报成需要人介入。
"""
from __future__ import annotations

import json
import time
import winsound
from enum import IntEnum
from pathlib import Path

from PySide6.QtCore import QObject, QTimer

from ..paths import DATA_DIR

# 同一告警的静默窗口：这段时间内重复触发只更新记录，不再发声
DUPLICATE_WINDOW = 5 * 60
# 静默窗口过后仍在活动状态，再响一次
ESCALATE_AFTER = 5 * 60
# 持续未处理多久才值得发远程
REMOTE_AFTER = 30 * 60
# 远程队列最多积压多少条，防止文件无限增长
REMOTE_QUEUE_LIMIT = 500


class Level(IntEnum):
    INFO = 1
    WARN = 2
    URGENT = 3


LABELS = {Level.INFO: "完成", Level.WARN: "需要看看", Level.URGENT: "需要人工介入"}

# 系统自带音效，不走外部资源
SOUNDS = {
    Level.INFO: "Windows Notify Email.wav",
    Level.WARN: "Windows Exclamation.wav",
    Level.URGENT: "Windows Critical Stop.wav",
}


STARTUP_TITLE = "有上次遗留的告警"
STALE_HOURS = 24


def prune_queue(queue_path: Path, invoice_root=None, now=None) -> list[dict]:
    """按真实情况清理告警队列并写回，返回仍然有效的条目（用户 2026-11-23：告警要实时，不要每次出现旧记录）。

    - 「有上次遗留的告警」是启动提示本身，不算告警（原来它会升级写进队列，下次启动又被算进去，越滚越多）；
    - 标题是 PDF 文件名的：当前发票路径里还有这个文件（没改名为已录、没删）才保留；
    - 其他告警超过 24 小时视为过期；
    - 同一标题 + 内容只留最新一条。
    """
    import json
    from datetime import datetime, timedelta
    queue_path = Path(queue_path)
    if not queue_path.is_file():
        return []
    now = now or datetime.now()
    names = None
    if invoice_root:
        try:
            root = Path(invoice_root)
            if root.is_dir():
                names = {p.name for p in root.rglob("*.pdf")}
        except OSError:
            names = None
    latest: dict[tuple, dict] = {}
    for raw in queue_path.read_text(encoding="utf-8").splitlines():
        try:
            item = json.loads(raw)
        except (ValueError, TypeError):
            continue
        title = str(item.get("title") or "")
        if title == STARTUP_TITLE:
            continue
        if title.lower().endswith(".pdf"):
            if names is not None and title not in names:
                continue
        else:
            try:
                created = datetime.fromisoformat(str(item.get("created")))
            except ValueError:
                created = None
            if created is None or now - created > timedelta(hours=STALE_HOURS):
                continue
        latest[(title, str(item.get("detail") or ""))] = item
    kept = list(latest.values())
    text = "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in kept)
    try:
        from ..paths import atomic_write_text
        atomic_write_text(queue_path, text)
    except Exception:
        pass
    return kept


class AlertCenter(QObject):
    """告警的唯一出口。所有需要提醒用户的地方都调 raise_alert()。"""

    def __init__(self, parent=None, tray=None, remote_path: Path | None = None, window=None):
        super().__init__(parent)
        self.tray = tray
        self.window = window
        self.remote_path = Path(remote_path) if remote_path else DATA_DIR / "alerts" / "pending.jsonl"
        self._active: dict[str, dict] = {}
        self._timer = QTimer(self)
        self._timer.setInterval(60_000)
        self._timer.timeout.connect(self._escalate)
        self._timer.start()

    # ---------- 窗口提醒 ----------

    def _flash(self, level: Level) -> None:
        """任务栏闪烁。

        为什么要有：声音在系统静音或设备选错时听不到，托盘通知可能被 Win11 折叠，
        而任务栏闪烁是最后一道"跑不掉"的视觉信号——人回到工位一眼就能看到。
        用 FlashWindowEx，零依赖。
        """
        handle = self._window_handle()
        if not handle:
            return
        try:
            import ctypes
            from ctypes import wintypes

            class FLASHWINFO(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wintypes.UINT),
                    ("hwnd", wintypes.HWND),
                    ("dwFlags", wintypes.DWORD),
                    ("uCount", wintypes.UINT),
                    ("dwTimeout", wintypes.DWORD),
                ]

            FLASHW_ALL = 0x00000003
            FLASHW_TIMERNOFG = 0x0000000C
            # URGENT 一直闪到窗口被激活，WARN 闪 5 次就停
            flags = FLASHW_ALL | (FLASHW_TIMERNOFG if level >= Level.URGENT else 0)
            count = 0 if level >= Level.URGENT else 5
            info = FLASHWINFO(ctypes.sizeof(FLASHWINFO), handle, flags, count, 0)
            ctypes.windll.user32.FlashWindowEx(ctypes.byref(info))
        except Exception:
            pass

    def _window_handle(self) -> int | None:
        if self.window is None:
            return None
        try:
            handle = int(self.window.winId())
            return handle or None
        except Exception:
            return None

    def _bring_forward(self) -> None:
        """URGENT 把窗口提到前台。

        不提的话，人回来看到的是最小化的图标，得先想起来点开才知道出事了。
        """
        if self.window is None:
            return
        try:
            from PySide6.QtCore import Qt
            if self.window.isMinimized():
                self.window.setWindowState(self.window.windowState() & ~Qt.WindowState.WindowMinimized)
            self.window.show()
            self.window.raise_()
            self.window.activateWindow()
        except Exception:
            pass

    # ---------- 对外接口 ----------

    def raise_alert(self, level: Level, title: str, detail: str = "", key: str = "", force: bool = False) -> bool:
        """触发一条告警。返回 True 表示这次真的发声/通知了。

        key 用来标识"同一个问题"：同一张票的同一种失败用同一个 key，
        这样重复触发只更新记录、不重复吵人。
        """
        now = time.monotonic()
        ident = key or title
        record = self._active.get(ident)
        if record and not force and now - record["last_sound"] < DUPLICATE_WINDOW:
            record["detail"] = detail or record["detail"]
            record["count"] += 1
            return False

        first = record["first"] if record else now
        self._active[ident] = {
            "level": level, "title": title, "detail": detail,
            "first": first, "last_sound": now, "last_remote": record["last_remote"] if record else 0.0,
            "count": (record["count"] + 1) if record else 1,
        }
        self._notify(level, title, detail)
        return True

    def resolve(self, key: str) -> None:
        """问题处理完了，停止后续升级。"""
        self._active.pop(key, None)

    def resolve_all(self) -> None:
        self._active.clear()

    @property
    def pending(self) -> dict[str, dict]:
        """当前还没处理的告警，供界面展示。"""
        return dict(self._active)

    # ---------- 内部 ----------

    def _notify(self, level: Level, title: str, detail: str) -> None:
        self._sound(level)
        self._flash(level)
        if level >= Level.URGENT:
            self._bring_forward()
        if self.tray is not None:
            try:
                icon = self.tray.icon()
                self.tray.showMessage(
                    f"{LABELS.get(level, '提示')} · {title}",
                    detail or title,
                    self.tray.messageIcon() if hasattr(self.tray, "messageIcon") else icon,
                    8000,
                )
            except Exception:
                pass

    @staticmethod
    def _sound(level: Level) -> None:
        """播系统提示音。异步播，不阻塞界面。"""
        name = SOUNDS.get(level, "Windows Notify Email.wav")
        media = Path("C:/Windows/Media") / name
        try:
            if media.is_file():
                winsound.PlaySound(str(media), winsound.SND_FILENAME | winsound.SND_ASYNC)
            else:
                winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
        except Exception:
            try:
                winsound.MessageBeep()
            except Exception:
                pass

    def _escalate(self) -> None:
        """每分钟检查一次：静默窗口过了还没处理的，再响；够久了写远程队列。"""
        now = time.monotonic()
        for ident, record in list(self._active.items()):
            if now - record["last_sound"] >= ESCALATE_AFTER:
                self._sound(record["level"])
                record["last_sound"] = now
            if record["level"] >= Level.URGENT and now - record["first"] >= REMOTE_AFTER:
                if now - record["last_remote"] >= REMOTE_AFTER:
                    self._enqueue_remote(record)
                    record["last_remote"] = now

    def _enqueue_remote(self, record: dict) -> None:
        """写远程告警队列，由外部定时任务投递 Agent Mail。"""
        entry = {
            "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "level": LABELS.get(record["level"], "提示"),
            "title": record["title"],
            "detail": record["detail"],
            "count": record["count"],
            "waited_minutes": round((time.monotonic() - record["first"]) / 60, 1),
        }
        try:
            self.remote_path.parent.mkdir(parents=True, exist_ok=True)
            # E 盘 exFAT 不能覆盖写，只能追加；走低层 O_APPEND
            import os
            fd = os.open(str(self.remote_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o666)
            try:
                os.write(fd, (json.dumps(entry, ensure_ascii=False) + "\n").encode("utf-8"))
            finally:
                os.close(fd)
        except OSError:
            pass
        # 写完立刻异步投递一次：等定时任务太慢（小时级），而告警的价值就在及时。
        # 投递失败不影响应用，条目留在队列里由定时任务兜底。
        try:
            import subprocess
            import sys
            dispatcher = Path(__file__).resolve().parents[2] / "scripts" / "alert_dispatch.py"
            if dispatcher.is_file():
                subprocess.Popen(
                    [sys.executable, str(dispatcher)],
                    cwd=str(dispatcher.parents[1]),
                    creationflags=0x00000008,  # DETACHED_PROCESS
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
        except Exception:
            pass


# ---------- 状态映射：把流程状态翻译成告警 ----------

def alert_for_status(status: str) -> tuple[Level, str] | None:
    """流程状态 → 告警级别与说明。返回 None 表示不需要提醒。"""
    mapping = {
        "needs_review": (Level.URGENT, "识别结果需要人工核对"),
        "needs_attention": (Level.URGENT, "识别结果需要人工核对"),
        "failed": (Level.WARN, "处理失败，可重试"),
        "ERROR": (Level.WARN, "处理失败，可重试"),
        "PAUSED": (Level.URGENT, "流程已暂停，等待人工复核"),
        "DUPLICATE": (Level.INFO, "查到疑似重复发票"),
    }
    return mapping.get(status)

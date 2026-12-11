"""ERP 批量录票页：选票 → 生成录入数据 → 逐票驱动 ERP → 实时日志。

设计要点：
- 录入动作跑在**独立进程**（scripts/batch_entry.py），不在 GUI 线程里点 ERP。
  原因：pywinauto/UIA 需要 COM 初始化，放线程里易卡死；独立进程还能一键停止。
- 数据来自预检报告汇总的 ERP-ENTRY-DATA.json，与 CLI 完全同一份。
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QThread, QTimer, Qt, Signal
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QPlainTextEdit, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from .components import ModernTable, PrimaryButton, SecondaryButton, StatusIndicator
from .float_bar import FloatBar
from ..erp import entrydata
from ..paths import DATA_DIR, OUTPUT_DIR

PROJECT_ROOT = Path(__file__).resolve().parents[3]
BATCH_SCRIPT = PROJECT_ROOT / "scripts" / "batch_entry.py"
# 暂停用文件开关：GUI 写文件，录入子进程在检查点轮询它。
# 跨进程最稳，不依赖 Windows 挂起线程（挂起会把 pywinauto 卡在半途）。
# 与 scripts/erp_entry.py 的 PAUSE_FLAG 必须是同一个文件（都取 paths.DATA_DIR）
PAUSE_FLAG = DATA_DIR / "erp-pause.flag"
# R-107：与 scripts/batch_entry.py 的 STOP_FLAG / SELECTION_FILE 是同一组文件
STOP_FLAG = DATA_DIR / "erp-stop.flag"
SELECTION_FILE = DATA_DIR / "erp-selection.json"
# 本地指令文件：供外部自动化/盯差脚本触发本页已有按钮（AI 识别 / 刷新清单 / 开始录票 / 停止等），
# 统一放 DATA_DIR（R-37），写状态走 atomic_write_text（R-36）。
CMD_FILE = DATA_DIR / "erp-cmd.json"
CMD_STATUS_FILE = DATA_DIR / "erp-cmd-status.json"


class EntryRunner(QThread):
    """在子进程里跑 batch_entry.py，按行回传输出。"""

    line = Signal(str)
    finished_code = Signal(int)

    def __init__(self, keys: list[str], data_path: Path, company: str = "", parent=None, order_desc: bool = False):
        super().__init__(parent)
        self.keys = list(keys)
        self.order_desc = order_desc
        self.data_path = str(data_path)
        self.company = company
        self.proc: subprocess.Popen | None = None
        self._stopped = False

    def run(self) -> None:
        env = os.environ.copy()
        env["QUICKDICE_ENTRY_DATA"] = self.data_path
        env["QUICKDICE_LIVE_SELECTION"] = "1"     # R-107：界面启动的录票才读实时勾选文件
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        cmd = [sys.executable, str(BATCH_SCRIPT), "--invoices", ",".join(self.keys)]
        # 以前没传 --company：账套核验被跳过、QUICKDICE_COMPANY_ID 也设不上，
        # 新建供应商追加台账和 AI 读明细兜底都会静默失效（2026-11-20 修）。
        if self.company:
            cmd += ["--company", self.company]
        # 录票顺序跟「待录发票」列表一致（R-73）：降序时传 --order desc
        cmd += ["--order", "desc" if self.order_desc else "asc"]
        try:
            self.proc = subprocess.Popen(
                cmd, cwd=str(PROJECT_ROOT), stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                errors="replace", env=env, bufsize=1,
            )
        except OSError as exc:
            self.line.emit(f"[错误] 无法启动录入进程：{exc}")
            self.finished_code.emit(-1)
            return
        assert self.proc.stdout is not None
        for raw in self.proc.stdout:
            self.line.emit(raw.rstrip())
            if self._stopped:
                break
        self.finished_code.emit(self.proc.wait())

    def stop(self) -> None:
        self._stopped = True
        if self.proc is not None and self.proc.poll() is None:
            # N18：.venv 的 pythonw 是启动器，真正跑 batch_entry 的是它的子进程；
            # 只 terminate() 外层，里层会变成孤儿继续操作 ERP。按进程树整体结束。
            try:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.proc.pid)],
                               capture_output=True, creationflags=0x08000000)
            except OSError:
                pass
            try:
                self.proc.terminate()
            except OSError:
                pass


class OrientRunner(QThread):
    """把选中票的 PDF 转正（离线几何判据；模型可用时再定 0/180）。"""

    line = Signal(str)
    finished_code = Signal(int)

    def __init__(self, rows: dict, keys: list[str], parent=None):
        super().__init__(parent)
        self.rows = rows
        self.keys = list(keys)

    def run(self) -> None:
        from ..pdf.orient import apply as orient_apply
        import json as _json
        code = 0
        data = dict(self.rows)
        for key in self.keys:
            entry = data.get(key) or {}
            src = Path(entry.get("source_pdf") or "")
            if not src.is_file():
                self.line.emit(f"[跳过] {key}：找不到 PDF {src}")
                code = 1
                continue
            # 用户 2026-12-05：矫正后不另存 corrected\ 文件夹，直接替换原件（同名同位置）。
            # 转正结果先写到应用自己的临时目录，不放进发票文件夹（中途出错也不会被当成新票扫进去）；
            # 替换后登记指纹对照，识别结果和清单照旧对得上（见 orient_alias）
            from ..paths import DATA_DIR
            from ..orient_alias import replace_with_corrected
            out = DATA_DIR / "orient-tmp" / src.name
            out.parent.mkdir(parents=True, exist_ok=True)
            try:
                pages = orient_apply(src, out, use_model=False)
                turned = sum(1 for p in pages if p["need_rotate"])
                if turned:
                    replace_with_corrected(src, out)
                    self.line.emit(f"[完成] {key}：{len(pages)} 页，矫正 {turned} 页，已替换原文件 {src.name}")
                else:
                    # 不需要转正就不留副本：原来每张票都往用户的发票文件夹写一份 corrected\ 图片版 PDF（2026-11-22 实测）
                    self.line.emit(f"[完成] {key}：{len(pages)} 页，方向正常")
                    try:
                        out.unlink(missing_ok=True)
                        if out.parent.is_dir() and not any(out.parent.iterdir()):
                            out.parent.rmdir()
                    except OSError:
                        pass
            except Exception as exc:
                code = 1
                self.line.emit(f"[失败] {key}：{type(exc).__name__}: {exc}")
        try:
            if any((data.get(k) or {}).get("source_pdf") != (self.rows.get(k) or {}).get("source_pdf")
                   for k in data):
                # N19：E 盘 exFAT 不能直接覆盖已存在文件（R-36），原来 write_text 一旦触发就抛错，
                # 线程不发 finished_code，录票永远停在「正在检查 PDF 方向…」
                from ..paths import atomic_write_text
                if atomic_write_text(entrydata.DEFAULT_OUT, _json.dumps(data, ensure_ascii=False, indent=2)):
                    self.line.emit("录入数据已更新为矫正后的 PDF 路径")
                else:
                    code = 1
                    self.line.emit("[error] 录入数据写回失败，矫正后的 PDF 路径未生效")
        finally:
            self.finished_code.emit(code)


class ErpEntryPage(QWidget):
    HEADERS = ["选择", "发票号", "供应商", "类型", "识别", "发票日期", "金额", "明细行", "预检问题"]

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.rows: dict[str, dict] = {}
        self.runner: EntryRunner | None = None
        self.log_path: Path | None = None
        self._build()

    # ---------- UI ----------
    def _build(self) -> None:
        from .components import ProgressIndicator
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(10)

        # ---------- ① 识别与生成 ----------
        box.addWidget(self._section_label("① 识别与生成"))
        gen = QHBoxLayout()
        gen.setSpacing(10)
        self.gen_status = StatusIndicator("尚未识别")
        gen.addWidget(self.gen_status)
        self.gen_detail = QLabel("读取预检报告…")
        self.gen_detail.setObjectName("subtitle")
        # 不要给 stretch，否则它吃满剩余宽度、把右边两个按钮推到看不见的地方
        gen.addWidget(self.gen_detail)
        gen.addStretch(1)
        # 两条流程差别很大，拆成两个按钮（原打算用 QMenu，但 SecondaryButton 的样式
        # 覆盖了 setMenu 的点击区域，点了只高亮不弹菜单，2026-11-20 实测确认）。
        self.reidentify_btn = SecondaryButton("AI 识别")
        self.reidentify_btn.clicked.connect(lambda: self.reidentify("ai"))
        gen.addWidget(self.reidentify_btn)
        self.ocr_btn = SecondaryButton("OCR")
        self.ocr_btn.setToolTip("本地 OCR：快、不花 token，但英文 OCR 读不了阿拉伯语字段")
        self.ocr_btn.clicked.connect(lambda: self.reidentify("ocr"))
        gen.addWidget(self.ocr_btn)
        box.addLayout(gen)
        self.gen_progress = ProgressIndicator()
        # 识别过程可视化：用户 2026-11-20 反馈"点完识别没有任何反馈，卡住/成功/
        # 过程/结果全看不到"。这里补三样：进度条、当前文件、已用时间。
        # 时钟每秒跳一次，就算某张票很慢，用户也能看出程序还活着。
        self._run_started: float = 0.0
        self._run_total = 0
        self._run_current = 0
        self._run_detail = ""
        self._last_logged_detail = ""
        self._run_timer = QTimer(self)
        self._run_timer.setInterval(1000)
        self._run_timer.timeout.connect(self._tick_clock)
        box.addWidget(self.gen_progress)
        self.gen_output = QLabel("")
        self.gen_output.setObjectName("muted")
        self.gen_output.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        box.addWidget(self.gen_output)

        # ---------- ② 录入 ERP ----------
        box.addWidget(self._section_label("② 录入 ERP"))
        self.account_banner = QLabel("")
        self.account_banner.setWordWrap(True)
        self.account_banner.setObjectName("inlineFeedback")
        box.addWidget(self.account_banner)
        # 顶栏已经显示账套状态，这行重复；保留控件（_refresh_account 还在用它写文案）
        # 只是不展示，避免同一个信息在页内出现两次（用户 2026-11-20 要求）
        self.account_banner.hide()

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.refresh_btn = SecondaryButton("刷新清单")
        self.refresh_btn.setToolTip("用已有识别结果重新生成待录清单（不调用识别模型）：去掉已改名为 PUR-…（已录）的票")
        # 刷新清单不走 reload()——那条路径会连带重算账套样式（unpolish/polish），整页闪一下。
        # 2026-11-22 改为 rebuild()：用户录完会把 PDF 改名为 PUR-…，只重读旧 JSON 去不掉这些已录票；
        # rebuild 只用已有识别结果生成，不发识别请求（单位 / 阿语补全仍按原逻辑调用）。
        self.refresh_btn.clicked.connect(self.rebuild)
        self.build_btn = SecondaryButton("从预检报告生成数据")
        self.build_btn.clicked.connect(self.rebuild)
        self.all_btn = SecondaryButton("全选")
        self.all_btn.clicked.connect(lambda: self._check_all(True))
        self.none_btn = SecondaryButton("全不选")
        self.none_btn.clicked.connect(lambda: self._check_all(False))
        self.orient_btn = SecondaryButton("矫正 PDF 方向")
        self.orient_btn.clicked.connect(self.orient_pdfs)
        self.clean_btn = SecondaryButton("只选无问题")
        self.clean_btn.clicked.connect(self._check_clean)
        self.batch_btn = SecondaryButton("批次历史")
        self.batch_btn.clicked.connect(self.open_batches)
        self.dup_btn = SecondaryButton("检查重复发票")
        self.dup_btn.clicked.connect(self.check_duplicates)
        self.rename_btn = SecondaryButton("统一文件名")
        self.rename_btn.clicked.connect(self.normalize_names)
        self.run_btn = PrimaryButton("开始录票")
        self.run_btn.clicked.connect(self.start)
        self.pause_btn = SecondaryButton("暂停录票")
        self.pause_btn.clicked.connect(self.toggle_pause)
        self.pause_btn.setEnabled(False)
        self.stop_btn = SecondaryButton("终止录票")
        self.stop_btn.clicked.connect(self.stop)
        self.stop_btn.setEnabled(False)
        for widget in (self.build_btn, self.orient_btn, self.all_btn,
                       self.none_btn, self.clean_btn):
            widget.hide()          # 客户版不展示内部工具，功能仍在
        bar.addWidget(self.refresh_btn)
        bar.addWidget(self.dup_btn)
        bar.addWidget(self.rename_btn)
        bar.addWidget(self.batch_btn)
        bar.addStretch()
        bar.addWidget(self.run_btn)
        bar.addWidget(self.pause_btn)
        bar.addWidget(self.stop_btn)
        box.addLayout(bar)

        self.status = StatusIndicator("未开始")
        box.addWidget(self.status)

        from PySide6.QtWidgets import QSplitter
        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(6)
        left_layout.addWidget(QLabel("待录发票"))
        self.table = ModernTable(self.HEADERS)
        self.table.setMinimumHeight(240)
        self.table.itemDoubleClicked.connect(self._open_receipt)
        self.table.itemChanged.connect(self._on_check_changed)     # R-107：勾选一变立刻生效
        left_layout.addWidget(self.table, 1)
        split.addWidget(left)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(6)
        right_layout.addWidget(QLabel("录入日志"))
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(4000)
        self.log.setPlaceholderText("录入日志会显示在这里…")
        right_layout.addWidget(self.log, 1)
        split.addWidget(right)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        split.setSizes([760, 520])
        box.addWidget(split, 1)

        self.observe_label = QLabel("")
        self.observe_label.hide()
        self.reload()
        self._refresh_account()
        # N17（2026-11-22 实测）：账套核验原来只在启动时做一次。那一刻公司下拉还没载入（或 ERP 还没开），
        # 判成「尚未选择公司」→「开始录票」一直灰着，只能重启应用碰运气。改为每 5 秒复核一次（只读窗口标题，
        # 不点 ERP）；录票进行中不复核。
        self._account_timer = QTimer(self)
        self._account_timer.setInterval(5000)
        self._account_timer.timeout.connect(self._poll_account)
        self._account_timer.start()
        # 本地指令轮询：每 2 秒检查 data/erp-cmd.json，录票期间也保持轮询以支持暂停/终止/查状态
        self._last_cmd_id = ""
        self._cmd_timer = QTimer(self)
        self._cmd_timer.setInterval(2000)
        self._cmd_timer.timeout.connect(self._poll_cmd)
        self._cmd_timer.start()

    def _busy(self) -> bool:
        """录票（含前置的 PDF 转正）进行中：start() 打开「终止录票」，结束时关掉。"""
        runner = getattr(self, "runner", None)
        orient = getattr(self, "_orient_runner", None)
        return bool(self.stop_btn.isEnabled()
                    or (runner is not None and runner.isRunning())
                    or (orient is not None and orient.isRunning()))

    @staticmethod
    def _other_batches() -> list[int]:
        """系统里其他正在跑的 batch_entry 进程（命令行启动的，或上一个实例留下的孤儿）。"""
        try:
            import psutil
        except Exception:
            return []
        found = []
        for proc in psutil.process_iter(["pid", "cmdline"]):
            try:
                cmd = " ".join(proc.info.get("cmdline") or [])
            except Exception:
                continue
            if "batch_entry.py" in cmd:
                found.append(int(proc.info["pid"]))
        return found

    def _poll_account(self) -> None:
        # 录票中绝不能复核：_refresh_account 会重新启用「开始录票」，可能被重复点击
        if self._busy():
            return
        try:
            self._refresh_account()
        except Exception:
            pass

    def _select_keys(self, keys: list[str]) -> list[str]:
        """按票号精准勾选行，返回实际匹配并勾选的票号列表。"""
        wanted = {str(k).strip() for k in keys if str(k).strip()}
        matched = []
        for row in range(self.table.rowCount()):
            check = self.table.item(row, 0)
            num = self.table.item(row, 1)
            if check is None or num is None:
                continue
            key = str(num.data(Qt.ItemDataRole.UserRole) or num.text())
            hit = key in wanted or num.text() in wanted
            check.setCheckState(Qt.CheckState.Checked if hit else Qt.CheckState.Unchecked)
            if hit:
                matched.append(num.text())
        return matched

    def _write_cmd_status(self, cmd_id: str, action: str, ok: bool, detail: str = "") -> None:
        """把最近一次本地指令的执行结果与页面状态写到 data/erp-cmd-status.json（R-36）。"""
        import json as _json
        from ..paths import atomic_write_text
        payload = {
            "id": cmd_id,
            "action": action,
            "ok": bool(ok),
            "detail": detail,
            "at": datetime.now().isoformat(timespec="seconds"),
            "busy": self._busy(),
            "paused": bool(getattr(self, "_paused", False)),
            "recognizing": bool(getattr(self, "_run_started", 0.0)),
            "run_btn_enabled": bool(self.run_btn.isEnabled()),
            "reidentify_text": self.reidentify_btn.text(),
            "total_rows": len(getattr(self, "rows", {}) or {}),
            "selected_keys": self.selected(),
            "log_path": str(self.log_path) if self.log_path else "",
        }
        try:
            atomic_write_text(CMD_STATUS_FILE, _json.dumps(payload, ensure_ascii=False, indent=2))
        except Exception:
            pass

    def _poll_cmd(self) -> None:
        """轮询 data/erp-cmd.json 并分发本页已有动作，供外部盯差脚本安全驱动。"""
        import json as _json
        if not CMD_FILE.is_file():
            return
        try:
            raw = CMD_FILE.read_text(encoding="utf-8")
            cmd = _json.loads(raw)
        except Exception as exc:
            try:
                CMD_FILE.unlink(missing_ok=True)
            except OSError:
                pass
            self._write_cmd_status("", "invalid", False, f"指令文件解析失败：{exc}")
            return
        try:
            CMD_FILE.unlink(missing_ok=True)
        except OSError:
            pass
        if not isinstance(cmd, dict):
            self._write_cmd_status("", "invalid", False, "指令必须是 JSON 对象")
            return
        cmd_id = str(cmd.get("id") or "")
        if cmd_id and cmd_id == getattr(self, "_last_cmd_id", ""):
            return
        if cmd_id:
            self._last_cmd_id = cmd_id
        action = str(cmd.get("action") or "").strip().lower()
        ok, detail = self._dispatch_cmd(action, cmd)
        self._write_cmd_status(cmd_id, action, ok, detail)

    def _dispatch_cmd(self, action: str, cmd: dict) -> tuple[bool, str]:
        """执行单条本地指令（全部走本页已有按钮入口，不绕过账套核验）。"""
        try:
            if action == "status":
                return True, "ok"
            if action == "stop":
                self.stop()
                return True, "已请求停止录票"
            if action == "pause":
                if not self._busy():
                    return False, "当前未在录票，无需暂停"
                if not getattr(self, "_paused", False):
                    self.toggle_pause()
                return True, "已请求暂停录票"
            if action == "resume":
                if getattr(self, "_paused", False):
                    self.toggle_pause()
                return True, "已请求继续录票"
            if self._busy():
                return False, "录票进行中，拒绝并发指令"
            if action == "reidentify":
                if getattr(self, "_run_started", 0.0):
                    return False, "识别进行中，拒绝重复触发"
                engine = str(cmd.get("engine") or "ai").strip().lower()
                if engine not in ("ai", "ocr"):
                    return False, f"不支持的识别引擎：{engine}"
                self._log(f"[cmd] 收到本地指令：触发 {engine.upper()} 识别")
                self.reidentify(engine)
                return True, f"已触发 {engine} 识别"
            if action == "rebuild":
                self._log("[cmd] 收到本地指令：刷新清单（重建录入数据）")
                self.rebuild()
                return True, f"已重建清单，共 {len(self.rows)} 张"
            if action == "reload":
                self.reload()
                return True, f"已重载清单，共 {len(self.rows)} 张"
            if action == "check_duplicates":
                self.check_duplicates()
                return True, "已执行重复发票检查"
            if action == "select":
                mode = str(cmd.get("mode") or "").strip().lower()
                keys = cmd.get("keys")
                if isinstance(keys, list):
                    matched = self._select_keys([str(k) for k in keys])
                    return True, f"已勾选 {len(matched)} 张"
                if mode == "all":
                    self._check_all(True)
                    return True, f"已全选 {len(self.selected())} 张"
                if mode == "none":
                    self._check_all(False)
                    return True, "已全不选"
                if mode == "clean":
                    self._check_clean()
                    return True, f"已选无问题 {len(self.selected())} 张"
                return False, "select 指令缺少 mode 或 keys"
            if action == "start":
                if getattr(self, "_run_started", 0.0):
                    return False, "识别进行中，请等待识别完成后再录票"
                keys = cmd.get("keys")
                if isinstance(keys, list):
                    self._select_keys([str(k) for k in keys])
                if not self.run_btn.isEnabled():
                    detail = self._refresh_account()
                    if not self.run_btn.isEnabled():
                        return False, f"开始录票不可用：{detail}"
                chosen = self.selected()
                if not chosen:
                    return False, "没有勾选任何待录票"
                self._log(f"[cmd] 收到本地指令：开始录票（{len(chosen)} 张）")
                self.start()
                return True, f"已启动录票，共 {len(chosen)} 张"
            return False, f"未知指令：{action}"
        except Exception as exc:
            self._log(f"[cmd] 执行指令 {action} 异常：{type(exc).__name__}: {exc}")
            return False, f"{type(exc).__name__}: {exc}"

    @staticmethod
    def _section_label(text: str) -> QLabel:
        label = QLabel(text)
        label.setStyleSheet("font-size:15px;font-weight:600;")
        return label

    # ---------- 账套核验 / 识别段 ----------
    def _refresh_account(self) -> str:
        """账套横幅：不一致直接红条 + 禁用开始。"""
        from .erp_account_guard import check
        # 注意 self.window 是 QWidget.window() 方法，不调用它拿到的是方法对象，
        # getattr 永远返回 None → 公司名恒为空 → 恒判"尚未选择公司" →
        # 「开始录入」永远灰着（2026-11-20 定位，之前一直误以为是下拉框没选）。
        name = ""
        try:
            root = self.window() if callable(getattr(self, "window", None)) else None
        except Exception:
            root = None
        for holder in (root, self.window):
            box = getattr(holder, "company_box", None) if holder is not None else None
            if box is not None:
                try:
                    name = box.currentText().strip()
                except Exception:
                    name = ""
                if name:
                    break
        result = check(name)
        tone = "success" if result.ok else ("warning" if result.erp_name else "error")
        icon = {"success": "●", "warning": "●", "error": "●"}[tone]
        self.account_banner.setProperty("tone", tone)
        self.account_banner.style().unpolish(self.account_banner)
        self.account_banner.style().polish(self.account_banner)
        self.account_banner.setText(f"{icon} ERP 当前账套：{result.erp_name or '未连接'} — {result.detail}")
        can_run = result.ok
        busy = self._busy() if hasattr(self, "stop_btn") else False
        # N18：别的录票进程还活着（孤儿 / 命令行跑批）时不许再开一批，两批会同时操作 ERP
        others = [] if busy else self._other_batches()
        if others and not getattr(self, "_warned_others", False):
            self._log(f"[error] 检测到另一个录票进程仍在运行（PID {others}），为避免两批同时操作 ERP，"
                      "「开始录票」暂不可用；请先结束它")
            self._warned_others = True
        if not others:
            self._warned_others = False
        self.run_btn.setEnabled(can_run and not busy and not others)
        self.run_btn.setToolTip("另一个录票进程仍在运行，先结束它" if others
                                else ("" if can_run else "账套与配置不一致，先切换 ERP 账套再录入"))
        return result.detail

    def _refresh_generation(self) -> None:
        """顶部识别段：读预检报告，显示票数/明细行数/输出目录。"""
        rows = getattr(self, "rows", {}) or {}
        tickets = len(rows)
        lines = sum(len(r.get("lines") or []) for r in rows.values())
        self.gen_status.set_status("已完成" if tickets else "尚无数据",
                                   "success" if tickets else "neutral")
        # 识别运行中不要覆盖进度文字：这里每刷新一次都会把
        # "3 / 7 · 文件名 · 已用 00:42" 冲成 "0 票 · 0 行明细"（2026-11-20 实测）。
        if not self._run_started:
            self.gen_detail.setText(f"{tickets} 票 · {lines} 行明细")
        try:
            out_dir = entrydata.DEFAULT_OUT.parent
        except Exception:
            out_dir = str(OUTPUT_DIR)
        self.gen_output.setText(f"输出 → {out_dir} · 录入数据 {entrydata.DEFAULT_OUT.name}")

    def refresh_observation(self) -> None:
        """只读观测：上一批结果 + 手工时间线的耗时基线。"""
        import json
        parts = []
        record = entrydata.DEFAULT_OUT.parent / "BATCH-RUN.json"
        try:
            data = json.loads(record.read_text(encoding="utf-8"))
            results = data.get("results") or []
            if results:
                ok = sum(1 for r in results if r.get("ok"))
                seconds = [r.get("seconds", 0) for r in results if r.get("seconds")]
                median = sorted(seconds)[len(seconds) // 2] if seconds else 0
                parts.append(f"上一批 {len(results)} 票 · 成功 {ok} · 单票中位 {median:.0f}s")
        except (OSError, ValueError):
            pass
        timeline = DATA_DIR / "timeline-manual.jsonl"
        if timeline.is_file():
            try:
                gaps = []
                marks = []
                for line in timeline.read_text(encoding="utf-8").splitlines()[-400:]:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if row.get("kind") in ("focus", "dialog"):
                        marks.append(row)
                for prev, cur in zip(marks, marks[1:]):
                    try:
                        gap = (datetime.fromisoformat(cur["at"]) - datetime.fromisoformat(prev["at"])).total_seconds()
                    except (KeyError, ValueError):
                        continue
                    if 0 <= gap <= 300:
                        gaps.append((gap, (cur.get("title") or "无标题")[:24]))
                if gaps:
                    worst = max(gaps)
                    parts.append(f"手工基线最慢 {worst[0]:.0f}s（{worst[1]}）")
            except OSError:
                pass
        self.observe_label.setText(" · ".join(parts) or "暂无观测数据")

    # ---------- 识别进度可视化 ----------

    def start_run_clock(self, total: int = 0) -> None:
        """识别一启动就调用，让用户立刻看到"在跑"，而不是盯着没反应的界面。"""
        self._run_started = time.monotonic()
        self._run_total = max(int(total), 1)
        self._run_current = 0
        self._run_detail = "准备中…"
        try:
            self.gen_progress.setRange(0, self._run_total)
            self.gen_progress.setValue(0)
        except Exception:
            pass
        self._run_timer.start()
        self._refresh_run_text()

    def update_progress(self, current: int, total: int, detail: str = "") -> None:
        """主窗口推进来的进度：第几张 / 共几张 / 正在处理谁 / 已用多久。

        用户 2026-11-20 反馈：点完识别完全看不到情况，不知道在跑还是卡死。
        所以这里除了数字，还显示当前文件名和逐秒跳动的时钟——时间在走就说明
        程序活着，哪怕某张票慢也不会让人以为死了。
        """
        if not self._run_started:
            self.start_run_clock(total)
        self._run_total = max(int(total), 1)
        self._run_current = int(current)
        self._run_detail = detail or ""
        try:
            self.gen_progress.setRange(0, self._run_total)
            self.gen_progress.setValue(self._run_current)
        except Exception:
            pass
        self._refresh_run_text()
        # 识别过程中也写日志：原来只在跑完后一次性写，过程里日志面板一直是空的，
        # 用户看不出在做什么（2026-11-20 反馈）。
        if detail and detail != self._last_logged_detail:
            self._last_logged_detail = detail
            self._log(f"[识别] {self._run_current}/{self._run_total} · {detail}")

    def finish_run(self, summary: str = "", files=None) -> None:
        """识别结束：停表，把结果留在界面上，并逐张写日志。

        用户 2026-11-20 反馈：识别完只在日志里看到一行"触发 AI 识别"，
        完全不知道识别了什么、成功还是失败。这里逐张记一行结果。
        """
        if files:
            for record in files:
                name = str(record.get("relative_path") or "").replace("\\", "/").rsplit("/", 1)[-1]
                status = str(record.get("status") or "")
                error = str(record.get("error") or "")
                ok = status in ("extracted", "generated_with_warnings", "draft_not_importable")
                mark = "成功" if ok else "失败" if status == "failed" else status
                line = f"[识别] {name} → {mark}"
                if record.get("ai_reused"):
                    line += "（复用缓存）"
                if error:
                    line += f" · {error}"
                self._log(line)
        """识别结束：停表，把结果留在界面上，不要一闪就没。"""
        if self._run_started:
            elapsed = int(time.monotonic() - self._run_started)
            clock = f"{elapsed // 60:02d}:{elapsed % 60:02d}"
            tail = f"    用时 {clock}"
        else:
            tail = ""
        self._run_timer.stop()
        self._run_started = 0.0
        if summary:
            self.gen_detail.setText(summary + tail)
        # 识别完按钮语义就变了：再点一次是强制全部重跑
        if files:
            self.reidentify_btn.setText("再次识别")

    def stop_run_clock(self) -> None:
        self._run_timer.stop()
        self._run_started = 0.0

    def _tick_clock(self) -> None:
        if self._run_started:
            self._refresh_run_text()

    def _refresh_run_text(self) -> None:
        if not self._run_started:
            return
        elapsed = int(time.monotonic() - self._run_started)
        clock = f"{elapsed // 60:02d}:{elapsed % 60:02d}"
        text = f"{self._run_current} / {self._run_total}"
        if self._run_detail:
            text += f" · {self._run_detail}"
        try:
            self.gen_detail.setText(f"{text}    已用 {clock}")
        except Exception:
            pass

    def reidentify(self, engine: str = "ai") -> None:
        """重新识别本批发票。

        两条流程差别很大，必须让用户能选：
          ai  —— fast_live + Gemini native_pdf，直接把 PDF 交给模型读图。
                 扫描件、阿拉伯语混排的沙特发票只有这条准（2026-11-20 实测：
                 OCR 那条对同一批票只填出 2~19/29 个字段）。
          ocr —— invoice_review 的本地 OCR（rapid-ppv5-en），快、不花 token，
                 但英文 OCR 读不了阿拉伯语字段。
        """
        window = self.window
        # 按钮文字是"再次识别"时才全部重跑；否则跳过台账里已识别的票。
        # N4：再以识别台账复核一次——台账没覆盖全部 PDF 时绝不全部重跑（原来只看表格标记，
        # 20 张里台账只记了 2 张也会整批重跑，白花 18 张的钱）。
        done, total = self._recognition_state()
        force = self.reidentify_btn.text().startswith("再次") and total > 0 and done >= total
        if self.reidentify_btn.text().startswith("再次") and not force:
            self._log(f"[info] 识别台账只覆盖 {done}/{total} 张，按「只识别未识别的票」执行")
        try:
            window._force_reco = force
        except Exception:
            pass
        if engine == "ocr":
            launcher = getattr(window, "_launch_local_batch", None)
            label = "本地 OCR"
        else:
            launcher = getattr(window, "_start_fast_invoices", None)
            label = "AI 识别"   # N3：平台由模型页的默认模型决定，不写死 Gemini
        if launcher is None:
            self._log(f"[warn] 当前窗口没有{label}入口")
            return
        # N1：识别阶段原来只显示在界面日志框，不落盘；客户现场出问题无法事后查。
        # 识别开始就开一个日志文件，之后的 [识别] 进度、生成数据日志都写进去（录票开始时会换成录票日志）。
        from datetime import datetime as _dt
        self.log_path = OUTPUT_DIR / f"recognize-{_dt.now():%Y%m%d-%H%M%S}.log"
        self._log(f"日志文件：{self.log_path}")
        self._log(f"[info] 触发{label}…" + ("（再次识别：全部重跑）" if force else "（已识别的票会跳过）"))
        # 立刻开始计时并显示"准备中"，避免点了之后界面毫无动静
        self.start_run_clock()
        launcher()

    def reidentify_one(self, sha: str, key: str = "") -> None:
        """单票核对抽屉的「单独重新识别」：只对这一张强制重跑识别（含复验、票号复核），其余不动。"""
        window = self.window
        launcher = getattr(window, "_start_fast_invoices", None)
        if launcher is None or not sha:
            self._log("[warn] 当前窗口没有 AI 识别入口，无法单独重新识别")
            return
        try:
            window._force_reco = True
            window._restrict_reco = [sha]
        except Exception:
            return
        from datetime import datetime as _dt
        self.log_path = OUTPUT_DIR / f"recognize-{_dt.now():%Y%m%d-%H%M%S}.log"
        self._log(f"日志文件：{self.log_path}")
        self._log(f"[info] 单独重新识别 {key or sha[:12]}（只这一张，覆盖旧识别结果）")
        self.start_run_clock()
        launcher()

    def open_batches(self) -> None:
        from .drawers import BatchDrawer
        if not hasattr(self, "batch_drawer"):
            self.batch_drawer = BatchDrawer(self.window)
        self.batch_drawer.load()

    def _open_receipt(self, item) -> None:
        from .drawers import ReceiptDrawer
        # 双击任意单元格：用所在行的发票号取数据
        row = item.row()
        cell = self.table.item(row, 1)
        key = (cell.data(Qt.ItemDataRole.UserRole) if cell is not None else None) or (
            cell.text() if cell is not None else item.text())
        entry = (getattr(self, "rows", {}) or {}).get(key)
        if not entry:
            return
        preflight = entrydata.preflight_for(key) if hasattr(entrydata, "preflight_for") else None
        if not hasattr(self, "receipt_drawer"):
            self.receipt_drawer = ReceiptDrawer(self.window)
        self.receipt_drawer.show_ticket(key, entry, preflight)

    # ---------- 数据 ----------
    def _refresh_list_only(self) -> None:
        """只刷新待录发票列表，不动账套样式和顶部区域。"""
        try:
            self.rows = entrydata.load()
            self._fill_table()
            if self.rows:
                self.status.set_status(f"已载入 {len(self.rows)} 张待录票", "success")
            else:
                self.status.set_status("未找到录入数据，请先点「AI 识别」", "warning")
        except Exception as exc:
            self.status.set_status(f"刷新失败：{exc}", "error")

    def reload(self) -> None:
        self.rows = entrydata.load()
        # 数据属于别家公司/别的目录时不能展示：换完发票目录后列表还挂着上一次的结果，
        # 按钮也会误显示「再次识别」（2026-11-21 实测）。按 source_pdf 与当前目录比对过滤。
        try:
            root = (self.window._current_config().invoice_root or "").replace("/", "\\").rstrip("\\").lower()
        except Exception:
            root = ""
        if root and self.rows:
            kept = {
                key: value
                for key, value in self.rows.items()
                if root in str(value.get("source_pdf") or "").replace("/", "\\").lower()
            }
            if len(kept) != len(self.rows):
                self.rows = kept
        self._refresh_generation()
        self._fill_table()
        # 本批全部识别过 → 按钮变「再次识别」，重启后也保持；
        # 否则仍是「AI 识别」，点击时跳过已识别的票（2026-11-21 要求）。
        # 2026-11-26 实测：这里原来按表格 recognized 标记改按钮，把 _fill_table 按识别台账（N4）设好的
        # 「再次识别」又改回「AI 识别」（台账 20/20 仍显示 AI 识别，点了只会跳过）。统一以识别台账为准
        done, total = self._recognition_state()
        self.reidentify_btn.setText("再次识别" if total > 0 and done >= total else "AI 识别")
        if not self.rows:
            self.status.set_status("未找到录入数据，请先点「AI 识别」或「刷新清单」", "warning")
        else:
            self.status.set_status(f"已载入 {len(self.rows)} 张待录票", "success")
        # 每次重载都重算账套与「开始录入」可用性。原来只在 __init__ 里算一次，
        # 公司为空就永远灰着，用户切了公司也不会恢复（2026-11-20 实测）。
        self._refresh_account()

    def rebuild(self) -> None:
        try:
            # 带上台账目录，否则供应商全被判成「新」（2026-11-20 用户反馈）
            reference_root = None
            company_id = None
            stock_rules = None
            period = None
            target_month = None
            invoice_root = None
            extraction_root = None
            company_vat = None
            use_cost_center = True
            root = None
            try:
                # self.window 是构造时传入的主窗口对象，不是 QWidget.window() 方法。
                # 加 () 会 TypeError 被外层吞掉，root 恒为 None，台账/编码规则/日期
                # 全拿不到（2026-11-21 日志：root=NoneType rules=0 ref=无）。
                root = getattr(self, "window", None)
            except Exception as exc:
                self._log(f"[warn] 取主窗口失败：{type(exc).__name__}: {exc}")
            if root is not None and hasattr(root, "_current_config"):
                try:
                    config = root._current_config()
                    # CompanyConfig 是 dataclass，不能当 dict 用 .get()
                    reference_root = getattr(config, "reference_root", None) or None
                    period = getattr(config, "period", None)
                    target_month = getattr(config, "target_month", None)
                    # N12：只生成当前公司配置的发票路径里的票（用户 2026-11-22：只录这个路径内的票）
                    invoice_root = getattr(config, "invoice_root", None) or None
                    # N14 / N15：识别结果目录、本公司 VAT 取当前配置，不用写死的默认值
                    extraction_root = getattr(config, "output_root", None) or None
                    company_vat = getattr(config, "company_vat", None) or None
                    use_cost_center = bool(getattr(config, "use_cost_center", True))
                except Exception as exc:
                    self._log(f"[warn] 读取配置失败：{type(exc).__name__}: {exc}")
                # 编码规则单独兜异常：这里失败不能把 reference_root 一起废掉。
                try:
                    company_id = getattr(root, "company_id", None)
                    if company_id is not None and hasattr(root, "store"):
                        stock_rules = root.store.stock_rules(int(company_id))
                except Exception as exc:
                    self._log(f"[warn] 读取编码规则失败：{type(exc).__name__}: {exc}")
            self._log(
                f"[debug] 重建参数 root={type(root).__name__} company={company_id} "
                f"ref={'有' if reference_root else '无'} rules={len(stock_rules or [])} "
                f"period={period} target={target_month}"
            )
            if reference_root:
                self._log(f"[info] 台账目录：{reference_root}")
            else:
                self._log("[warn] 未配置台账目录，供应商类型将无法判定")
            if stock_rules:
                disabled = [r["name"] for r in stock_rules if not r.get("enabled")]
                self._log(f"[info] 编码规则：{len(stock_rules)} 组，禁用 {len(disabled)} 组 {disabled}")
            if invoice_root:
                self._log(f"[info] 发票路径：{invoice_root}（只生成这个路径里的票）")
            # 只留待录票的最新一份识别结果，已录（已改名）/ 不在本路径 / 旧版本的识别数据清掉（2026-11-22 用户要求）
            if invoice_root and extraction_root and company_id is not None:
                try:
                    from ..cleanup import prune_recognition_data
                    name = root.company_box.currentText().strip() if hasattr(root, "company_box") else ""
                    pruned = prune_recognition_data(extraction_root, company_id, invoice_root, name)
                    if pruned.get("removed_files") or pruned.get("removed_dirs"):
                        self._log(f"[info] 已清理旧识别数据：{pruned['removed_files']} 个文件、"
                                  f"{pruned['removed_dirs']} 个批次目录；保留待录票 {pruned['kept']} 份")
                except Exception as exc:
                    self._log(f"[warn] 清理旧识别数据失败：{type(exc).__name__}: {exc}")
            extra = {"extraction_root": extraction_root} if extraction_root else {}
            if company_vat:
                extra["company_vat"] = company_vat
            if not use_cost_center:
                extra["use_cost_center"] = False
                self._log("[info] 申报参数：录票时不选 Cost Center Account（该步跳过）")
            self.rows = entrydata.build(
                reference_root=reference_root,
                company_id=company_id,
                stock_rules=stock_rules,
                period=period,
                target_month=target_month,
                invoice_root=invoice_root,
                **extra,
            )
            stats = getattr(entrydata, "LAST_BUILD_STATS", {}) or {}
            self._write_back_start_codes(root, company_id, stock_rules, stats.get("next_codes") or {})
            if stats.get("skipped_entered"):
                self._log(f"[info] 已改名为 PUR-…（已录）的票不再列出：{len(stats['skipped_entered'])} 张")
            if stats.get("skipped_outside"):
                self._log(f"[info] 不在当前发票路径里的识别结果已忽略：{stats['skipped_outside']} 份")
            for text in stats.get("unit_failures") or []:
                self._log(f"[error] 单位推断失败 {text}")
            missing = stats.get("unit_missing") or {}
            if missing:
                self._log(f"[warn] 仍缺单位：{sum(missing.values())} 行（{len(missing)} 张票）"
                          f" {dict(list(missing.items())[:6])}")
        except OSError as exc:
            self.status.set_status(f"生成失败：{exc}", "error")
            return
        self._fill_table()
        if self.rows:
            self.status.set_status(f"已生成 {len(self.rows)} 张票的录入数据", "success")
            self._log(f"录入数据：{entrydata.DEFAULT_OUT}")
        else:
            self.status.set_status("预检报告为空，没有可录入的票", "warning")

    def _write_back_start_codes(self, root, company_id, stock_rules, next_codes: dict) -> None:
        """发完号把各分组「下一个编号」写回发票编码规则的起始编号（用户 2026-11-22 要求）。

        让起始编号永远是最新的，下次录票不用再手填；也避免起始编号停在旧值、把已发的号再发一遍
        （实测：规则起始 MTRL-04478、实际已发到 4666，000095 拿到的号与 INV-26-1-000188 撞号）。
        只改起始编号，不动启用状态与替代分组。
        """
        if not next_codes or root is None or company_id is None or not hasattr(root, "store"):
            return
        try:
            from ..domain import StockRule
            rules = []
            changed = []
            for rule in stock_rules or root.store.stock_rules(int(company_id)):
                start = rule.get("start_code") or ""
                new = next_codes.get(rule["name"])
                if new and new != start:
                    changed.append(f"{rule['name']} {start or '—'} → {new}")
                    start = new
                rules.append(StockRule(rule["name"], bool(rule.get("enabled")), rule.get("replacement") or "", start))
            if not changed:
                return
            root.store.save_stock_rules(int(company_id), rules)
            self._log("[info] 发票编码规则起始编号已更新为最新：" + "；".join(changed))
            if hasattr(root, "_populate_stock"):
                root._populate_stock()
        except Exception as exc:
            self._log(f"[error] 回写发票编码规则起始编号失败：{type(exc).__name__}: {exc}（下次请手动核对起始编号）")

    @staticmethod
    def _has_error_issue(entry: dict) -> bool:
        return any(isinstance(d, dict) and d.get("level") == "error" for d in entry.get("issue_details") or [])

    def _fill_table(self) -> None:
        keys = list(self.rows)
        # N13：原来按行号沿用旧勾选，重新生成后行序一变，勾选就落到别的票上。改为按票号沿用。
        previous: dict[str, Qt.CheckState] = {}
        for r in range(self.table.rowCount()):
            check, num = self.table.item(r, 0), self.table.item(r, 1)
            if check is not None and num is not None:
                previous[str(num.data(Qt.ItemDataRole.UserRole) or num.text())] = check.checkState()
        self.table.setRowCount(len(keys))
        for row, key in enumerate(keys):
            entry = self.rows[key]
            blocked = self._has_error_issue(entry)
            if "issue_details" in entry:
                # 有级别信息：只有「必须核对」才默认不勾（全自动模式下建议核对 / 已自动处理不拦）
                default = not blocked
            else:
                default = not (entry.get("issues") or [])   # 老数据没有级别，沿用旧规则
            state = previous.get(key, Qt.CheckState.Checked if default else Qt.CheckState.Unchecked)
            auto_blocked = getattr(self, "_auto_unchecked", set())
            if key in auto_blocked and not blocked:
                # N16：上次是程序因「必须核对」自动取消的，不是用户手动取消；问题解除后回到默认勾选
                state = Qt.CheckState.Checked if default else Qt.CheckState.Unchecked
                auto_blocked.discard(key)
            if blocked:
                # N11（2026-11-22 用户确认）：有「必须核对」问题的票一律取消勾选，即使上次是勾着的
                state = Qt.CheckState.Unchecked
                auto_blocked.add(key)
            self._auto_unchecked = auto_blocked
            # 已有票保留用户的手动勾选：reload / 刷新清单 / 识别完成后重填
            # 都不能把「取消勾选」重置成全选（2026-11-20 用户实测）。
            item = self._check_item(state == Qt.CheckState.Checked)
            self.table.setItem(row, 0, item)
            payload = entrydata.preflight_for(key) or {}
            total = entry.get("invoice_total") or payload.get("invoice_total") or ""
            status_key = (entry.get("supplier_status")
                          or ("existing" if (entry.get("supplier_account") or "").strip() else "new"))
            status_text = {
                "existing": "老", "duplicate": "重", "candidate": "近",
                "new": "新", "manual": "手",
            }.get(status_key, "新")
            values = [
                key,
                (entry.get("supplier_name") or "").strip()[:24],
                status_text,
                "✓" if entry.get("recognized") else "—",
                entry.get("invoice_date") or "",
                f"{total} " if total else "—",
                str(len(entry.get("lines") or [])),
                "、".join(entry.get("issues") or []) or "—",
            ]
            for offset, value in enumerate(values, start=1):
                item = self.table.item(row, offset)
                if offset == 1:
                    if item is None:
                        item = QTableWidgetItem(str(value))
                        self.table.setItem(row, offset, item)
                    item.setData(Qt.ItemDataRole.UserRole, key)
                if item is None:
                    item = QTableWidgetItem()
                    self.table.setItem(row, offset, item)
                item.setText(str(value))
                if offset == len(values):
                    self._paint_issue_level(item, entry)
        self.table.resizeColumnsToContents()
        # 本批全部已识别过 → 按钮语义变成「再次识别」（重启后也要保持）。
        # N4：以当前公司的识别台账为准（不是表格里的 recognized 标记），两者口径不一致时会误判整批重跑
        done, total = self._recognition_state()
        self.reidentify_btn.setText("再次识别" if total > 0 and done >= total else "AI 识别")

    def showEvent(self, event) -> None:
        """切到本页时按识别台账重算按钮文字。2026-11-26 实测：启动时 reload() 早于公司配置加载，
        读到空目录 → 按钮定成「AI 识别」，之后再没人刷新，台账 20/20 也点不出「再次识别」。"""
        super().showEvent(event)
        try:
            if self.runner is None or not self.runner.isRunning():
                done, total = self._recognition_state()
                if total > 0:
                    self.reidentify_btn.setText("再次识别" if done >= total else "AI 识别")
        except Exception:
            pass

    def _recognition_state(self) -> tuple[int, int]:
        """(台账已覆盖, 发票目录 PDF 总数)。目录文件没变时复用上次结果，避免每次刷新都重算哈希。"""
        try:
            window = self.window
            root = window._current_config().invoice_root
            name = window.company_box.currentText().strip()
        except Exception:
            return 0, 0
        # N8（2026-11-22 实测）：启动时 invoice_root 还是空串，Path("") = 当前目录 = 整个项目，
        # 3572 个 PDF 全部算哈希，主窗口 3 分钟才出来。目录为空或不存在直接跳过。
        if not str(root or "").strip() or not Path(root).is_dir():
            return 0, 0
        try:
            files = sorted((str(p), p.stat().st_size, p.stat().st_mtime) for p in Path(root).rglob("*.pdf"))
        except OSError:
            return 0, 0
        from ..recognition_ledger import coverage, ledger_path
        try:
            ledger_mtime = ledger_path(name).stat().st_mtime
        except OSError:
            ledger_mtime = 0
        key = (root, name, tuple(files), ledger_mtime)
        cached = getattr(self, "_reco_cache", None)
        if cached and cached[0] == key:
            return cached[1]
        state = coverage(root, name)
        self._reco_cache = (key, state)
        return state

    @staticmethod
    def _paint_issue_level(item, entry: dict) -> None:
        """问题列按最高级别着色（B3）：error 红、warn 黄、仅 info 用默认色。

        只改颜色和提示，不改默认勾选逻辑（有任何问题仍默认不勾），避免改变录哪些票。
        """
        from PySide6.QtGui import QBrush, QColor
        from .tokens import TOKENS
        details = entry.get("issue_details") or []
        levels = {d.get("level") for d in details if isinstance(d, dict)}
        if "error" in levels:
            item.setForeground(QBrush(QColor(TOKENS.error)))
        elif "warn" in levels:
            item.setForeground(QBrush(QColor(TOKENS.warning)))
        else:
            item.setData(Qt.ItemDataRole.ForegroundRole, None)
        label = {"error": "必须核对", "warn": "建议核对", "info": "已自动处理"}
        tip = "\n".join(f"[{label.get(d.get('level'), d.get('level'))}] {d.get('text')}"
                        for d in details if isinstance(d, dict))
        item.setToolTip(tip or item.text())

    def _check_item(self, checked: bool = True):
        item = QTableWidgetItem()
        item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
        item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        return item

    def _check_all(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item is not None:
                item.setCheckState(state)

    def _check_clean(self) -> None:
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            # 原来写死第 5 列，实际是「发票日期」，日期永远非空 → 全部被取消勾选。按表头名取列
            problem = self.table.item(row, self.HEADERS.index("预检问题"))
            clean = problem is None or problem.text() in ("", "—")
            if item is not None:
                item.setCheckState(Qt.CheckState.Checked if clean else Qt.CheckState.Unchecked)

    def _write_selection(self) -> None:
        """R-107：把当前勾选写给录票进程（每张票开始前读）。"""
        try:
            import json
            from ..paths import atomic_write_text
            atomic_write_text(SELECTION_FILE, json.dumps({"keys": self.selected()}, ensure_ascii=False))
        except Exception as exc:
            self._log(f"[warn] 勾选同步失败：{exc}")

    def _on_check_changed(self, item) -> None:
        """R-107（用户 2026-12-06）：点一下勾选立刻生效——刷新统计；录票进行中马上同步给后台，
        取消勾选的还没轮到就跳过，新勾选的排到本批最后（后台按查重 / 必须核对同一口径再过一遍）。"""
        if item is None or item.column() != 0:
            return
        # 防抖 0.3s：刷新表格 / 全选全不选会一连串触发，合并成一次处理
        timer = getattr(self, "_check_timer", None)
        if timer is None:
            timer = self._check_timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(300)
            timer.timeout.connect(self._apply_check_change)
        timer.start()

    def _apply_check_change(self) -> None:
        keys = self.selected()
        if self._busy():
            before = set(getattr(self, "_synced_keys", []) or [])
            self._write_selection()
            added, removed = sorted(set(keys) - before), sorted(before - set(keys))
            parts = ([f"新勾选 {', '.join(added)}（排到本批最后）"] if added else []) + \
                    ([f"取消 {', '.join(removed)}（还没轮到就跳过）"] if removed else [])
            if parts:
                self._log(f"[勾选] {'；'.join(parts)}，已同步给录票进程，共勾选 {len(keys)} 张")
        self._synced_keys = list(keys)
        self.status.set_status(f"已勾选 {len(keys)} 张", "primary" if self._busy() else "success")

    def selected(self) -> list[str]:
        keys = []
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            num = self.table.item(row, 1)
            if item is not None and item.checkState() == Qt.CheckState.Checked and num is not None:
                keys.append(num.text())
        return keys

    # ---------- 执行 ----------
    def orient_pdfs(self) -> None:
        keys = self.selected()
        if not keys:
            self.status.set_status("没有勾选任何票", "warning")
            return
        self.status.set_status("正在矫正 PDF 方向…", "primary")
        self.orient_btn.setEnabled(False)
        self.runner_orient = OrientRunner(self.rows, keys, self)
        self.runner_orient.line.connect(self._log)
        self.runner_orient.finished_code.connect(self._orient_done)
        self.runner_orient.start()

    def _orient_done(self, code: int) -> None:
        self.orient_btn.setEnabled(True)
        self.status.set_status("PDF 矫正完成" if code == 0 else "PDF 矫正有失败项，见日志",
                               "success" if code == 0 else "warning")
        self.reload()

    def start(self) -> None:
        if self.runner is not None and self.runner.isRunning():
            return
        keys = self.selected()
        if not keys:
            self.status.set_status("没有勾选任何票", "warning")
            return
        self.log.clear()
        self.log_path = OUTPUT_DIR / f"erp-entry-{datetime.now():%Y%m%d-%H%M%S}.log"
        self._log(f"开始录入 {len(keys)} 张：{', '.join(keys)}")
        self._log(f"日志文件：{self.log_path}")
        self.run_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.pause_btn.setEnabled(True)
        self.pause_btn.setText("暂停录票")
        self._paused = False
        self._stop_requested = False
        try:
            PAUSE_FLAG.unlink(missing_ok=True)
            STOP_FLAG.unlink(missing_ok=True)
        except OSError:
            pass
        self._synced_keys = list(keys)
        self._write_selection()                   # R-107：录票进程每张票前读这份勾选
        if getattr(self, "float_bar", None) is None:
            self.float_bar = FloatBar()
            self.float_bar.pause_clicked.connect(self.toggle_pause)
            self.float_bar.stop_clicked.connect(self.stop)
        self.float_bar.set_paused(False)
        self.float_bar.show_at_corner()
        # 先把歪的 PDF 转正（客户无需关心这一步）
        self._pending_keys = list(keys)
        self.status.set_status("正在检查 PDF 方向…", "primary")
        self._orient_runner = OrientRunner(self.rows, keys, self)
        self._orient_runner.line.connect(self._log)
        self._orient_runner.finished_code.connect(self._orient_then_start)
        self._orient_runner.start()

    def _orient_then_start(self, code: int) -> None:
        keys = getattr(self, "_pending_keys", [])
        self.reload()
        self.status.set_status("录入中…请不要操作鼠标键盘", "primary")
        company = ""
        try:
            root = getattr(self, "window", None)
            cid = getattr(root, "company_id", None)
            if cid is not None and hasattr(root, "store"):
                for item in root.store.companies():
                    if str(item.get("id")) == str(cid):
                        company = str(item.get("name") or "")
                        break
        except Exception:
            company = ""
        self._log(f"[info] 账套：{company or '(未识别，账套核验会跳过)'}")
        self._hide_dialogs_for_run()
        self._minimize_for_run()
        order_desc = bool(getattr(getattr(self, "window", None), "entry_order_desc", False))
        self._log(f"[info] 录票顺序：按待录发票列表{'降序（Z→A）' if order_desc else '升序（A→Z）'}，从上到下")
        self.runner = EntryRunner(keys, entrydata.DEFAULT_OUT, company, self, order_desc=order_desc)
        self.runner.line.connect(self._log)
        self.runner.finished_code.connect(self._finished)
        self.runner.start()

    def stop(self) -> None:
        """R-107 两段式终止（用户 2026-12-06）：
        第一下 = 安全停止：写停止开关、解除暂停。录票进程在下一次键鼠动作前停——本票还没上传就放弃本单
        （没占凭证号）；已上传就把这张保存完再停，不留占号的半截单据。
        再点一下 = 立即强制结束进程（原来的做法）。"""
        if self.runner is None:
            return
        if not getattr(self, "_stop_requested", False) and self.runner.isRunning():
            self._stop_requested = True
            try:
                STOP_FLAG.parent.mkdir(parents=True, exist_ok=True)
                STOP_FLAG.write_text("1", encoding="utf-8")
                PAUSE_FLAG.unlink(missing_ok=True)
            except OSError as exc:
                self._log(f"[warn] 停止开关写入失败（改为立即结束）：{exc}")
            else:
                self._log("[停止] 已请求停止：没上传的票立刻放弃本单，已上传的保存完这张再停；"
                          "要立即结束请再点一次「终止录票」")
                self.status.set_status("正在安全停止…再点一次终止＝立即结束", "warning")
                self.stop_btn.setText("立即结束")
                return
        self._log("[停止] 正在结束后台录入进程…")
        self.runner.stop()
        self.status.set_status("已请求停止", "warning")
        self._finish_helpers()

    def toggle_pause(self) -> None:
        """暂停 / 继续：写文件开关，录入子进程在下一个检查点停下。"""
        paused = not getattr(self, "_paused", False)
        try:
            if paused:
                PAUSE_FLAG.parent.mkdir(parents=True, exist_ok=True)
                PAUSE_FLAG.write_text("1", encoding="utf-8")
                self._log("[暂停] 键鼠停在下一个动作之前，等你点继续")
            else:
                PAUSE_FLAG.unlink(missing_ok=True)
                self._log("[继续] 已恢复，流程接着跑")
        except OSError as exc:
            self._log(f"[warn] 暂停开关失败：{exc}")
            return
        self._paused = paused
        self.pause_btn.setText("继续录票" if paused else "暂停录票")
        bar = getattr(self, "float_bar", None)
        if bar is not None:
            bar.set_paused(paused)

    def _finish_helpers(self) -> None:
        """收尾三件事：清暂停开关、藏悬浮条、恢复用户输入法。

        输入法必须恢复：录入时强制切了英文，用户点停止会直接杀掉子进程，
        InputGuard 的退出恢复不会执行，不主动恢复就把用户锁在英文键盘上。
        """
        try:
            PAUSE_FLAG.unlink(missing_ok=True)
            STOP_FLAG.unlink(missing_ok=True)
            SELECTION_FILE.unlink(missing_ok=True)
        except OSError:
            pass
        self._paused = False
        self._stop_requested = False
        self.stop_btn.setText("终止录票")
        self.pause_btn.setEnabled(False)
        bar = getattr(self, "float_bar", None)
        if bar is not None:
            bar.set_paused(False)
            bar.hide()
        try:
            from ..erp.input_method import restore_input_method
            if restore_input_method():
                self._log("[info] 输入法已恢复")
            else:
                self._log("[warn] 输入法恢复失败，请手动切回")
        except Exception as exc:
            self._log(f"[warn] 恢复输入法失败：{type(exc).__name__}: {exc}")

    def _minimize_for_run(self) -> None:
        """录入前最小化自己。

        录票是坐标驱动 ERP 的，本窗口压在上面会挡住点击（也容易误点到本窗口）。
        跑完无论成败都还原，见 _restore_after_run。
        """
        try:
            window = self.window()
            self._was_minimized = bool(window.isMinimized())
            window.showMinimized()
        except Exception:
            pass

    def _restore_after_run(self) -> None:
        """录入结束还原窗口。失败更要还原，否则用户以为程序没了。"""
        try:
            window = self.window()
            window.showNormal()
            window.raise_()
            window.activateWindow()
        except Exception:
            pass

    def _finished(self, code: int) -> None:
        self._restore_after_run()
        self.run_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self._finish_helpers()
        if code == 0:
            self.status.set_status("全部录入成功", "success")
        else:
            self.status.set_status(f"录入结束，退出码 {code}（查看日志定位失败票）", "warning")
        self._log(f"[结束] 退出码 {code}")        # 失败必须报警：用户可能不在电脑前，只有日志留着等于没人知道
        self._offer_review()
        self._offer_rename()
        if code != 0:
            try:
                from .alerts import Level
                # N24：self.window 是构造时传入的主窗口对象，不是 QWidget.window() 方法；
                # 原来写 self.window() 抛 TypeError 被吞掉，「录票失败」告警从来没发出去过
                window = self.window
                center = getattr(window, "alerts", None)
                if center is not None:
                    center.raise_alert(Level.URGENT, "录票失败",
                                       f"退出码 {code}，请查看录入日志确认失败原因",
                                       key="erp-entry-failed", force=True)
            except Exception:
                pass

    def _hide_dialogs_for_run(self) -> None:
        """开始录票前把上一批的「需人工核实」表格和改名弹窗藏起来（不关、不丢）。

        2026-11-24 实测：改名弹窗设了「永远在最上层」，上一批结束弹出后一直盖在 ERP 上，
        新一批点 Back 全点在弹窗上，残留表单放弃不掉，连续多张在清场失败。录完再拿出来（见 _offer_rename 合并）。
        """
        for name in ("_review_dialog", "_rename_dialog"):
            dialog = getattr(self, name, None)
            try:
                if dialog is not None and dialog.isVisible():
                    dialog.hide()
                    self._log(f"[info] 录票期间先收起{'核实表格' if name == '_review_dialog' else '改名弹窗'}，录完再显示")
            except Exception:
                pass

    def _offer_review(self) -> None:
        """录入结束：弹「需要人工核实的发票」表格（用户 2026-11-23 要求），并把同样内容写进日志。"""
        try:
            import json as _json
            from .review_report import collect_review_rows, show_review_dialog
            from ..paths import EXTRACTION_DIR
            out_dir = entrydata.DEFAULT_OUT.parent
            record = _json.loads((out_dir / "BATCH-RUN.json").read_text(encoding="utf-8")) \
                if (out_dir / "BATCH-RUN.json").is_file() else {}
            keys = set(getattr(self, "_pending_keys", []) or [])
            results = [r for r in record.get("results") or [] if not keys or r.get("invoice") in keys]
            rows = entrydata.load() or getattr(self, "rows", {}) or {}
            long_file = EXTRACTION_DIR / "skipped-long.json"
            long_list = _json.loads(long_file.read_text(encoding="utf-8")) if long_file.is_file() else []
            try:
                root = self.window._current_config().invoice_root
            except Exception:
                root = ""
            review = collect_review_rows(results, rows, long_list, root)
        except Exception as exc:
            self._log(f"[warn] 生成人工核实清单失败：{type(exc).__name__}: {exc}")
            return
        if not review:
            self._log("[info] 本批没有需要人工核实的发票")
            return
        old = getattr(self, "_review_dialog", None)
        if old is not None:
            try:
                old.close()                       # 新表格替换上一批的（内容已按本批重算）
            except Exception:
                pass
        self._log(f"===== 需要人工核实的发票：{len(review)} 张 =====")
        for row in review:
            self._log(f"  {row['invoice']}｜{row['status']}｜{row['detail'].replace(chr(10), '；')}")
        self._review_dialog = show_review_dialog(self, review)   # 保住引用：非模态窗口没人引用会被回收

    def _offer_rename(self) -> None:
        """录入结束：本批录入成功的票，弹窗问是否改成「已录」文件名（2026-11-22 用户要求）。"""
        try:
            import json as _json
            from .rename_dialog import RenameDialog, build_plan
            record = _json.loads((entrydata.DEFAULT_OUT.parent / "BATCH-RUN.json").read_text(encoding="utf-8")) \
                if (entrydata.DEFAULT_OUT.parent / "BATCH-RUN.json").is_file() else {}
            keys = set(getattr(self, "_pending_keys", []) or [])
            results = [r for r in record.get("results") or [] if not keys or r.get("invoice") in keys]
            rows = entrydata.load() or getattr(self, "rows", {}) or {}
            plan = build_plan(results, rows)
        except Exception as exc:
            self._log(f"[warn] 生成改名清单失败：{type(exc).__name__}: {exc}")
            return
        # 应用重启过也不丢：没处理的改名清单存在 data/pending-renames.json（处理后清掉）
        from pathlib import Path as _P
        from ..paths import DATA_DIR, atomic_write_text
        pending_file = DATA_DIR / "pending-renames.json"
        try:
            saved = [(k, _P(s), _P(d)) for k, s, d in _json.loads(pending_file.read_text(encoding="utf-8"))]
        except Exception:
            saved = []
        seen0 = {str(src) for _k, src, _d in plan}
        plan = [item for item in saved if str(item[1]) not in seen0 and item[1].exists()] + list(plan)
        # 上一批还没处理的改名清单合并进来（录票期间被收起，见 _hide_dialogs_for_run），一次性给用户确认
        old = getattr(self, "_rename_dialog", None)
        if old is not None and not getattr(old, "_done", True):
            seen = {str(src) for _k, src, _d in plan}
            plan = [item for item in old.plan if str(item[1]) not in seen and item[1].exists()] + list(plan)
            try:
                old._done = True                  # 关掉旧弹窗但不算「拒绝改名」（内容已并入新弹窗）
                old.close()
            except Exception:
                pass
        if not plan:
            if self._extract_unentered():         # R-97：没有要改名的，直接挪未录票
                self.rebuild()
            return
        try:
            atomic_write_text(pending_file, _json.dumps([[k, str(s), str(d)] for k, s, d in plan], ensure_ascii=False, indent=1))
        except Exception:
            pass
        # R-117（用户 2026-12-07：应用要能自主运转、面向客户无人值守）：配置里开了「允许自动识别」（无人值守），
        # 录完直接改成「已录」文件名，不弹窗等人点。实测 12-07 夜里弹窗没人点，14 张已录票一直是旧文件名。
        unattended = False
        try:
            root = getattr(self, "window", None)
            unattended = bool(getattr(root._current_config(), "auto_authorize_recognition", False)) if root else False
        except Exception:
            unattended = False
        if unattended:
            from .rename_dialog import apply_plan
            self._log(f"[info] 无人值守：录入成功的 {len(plan)} 张直接改成已录文件名（不弹窗）")
            lines = apply_plan(plan)
            pending_file.unlink(missing_ok=True)
            self._renamed(lines)
            return
        dialog = RenameDialog(plan, self)
        dialog.renamed.connect(lambda _lines: pending_file.unlink(missing_ok=True))
        dialog.declined.connect(lambda: pending_file.unlink(missing_ok=True))
        dialog.renamed.connect(self._renamed)
        dialog.declined.connect(lambda: self._log("[info] 未自动改名（已关闭改名弹窗）"))
        # R-97：关掉改名弹窗也照样挪未录票（本批录成功但没改名的票按跑批记录排除，不会被挪走）
        dialog.declined.connect(lambda: self._extract_unentered() and self.rebuild())
        self._rename_dialog = dialog            # 保住引用：非模态窗口没人引用会被回收
        dialog.show()

    def _renamed(self, lines: list) -> None:
        for line in lines:
            self._log(line)
        self._extract_unentered()                 # R-97：改完名再挪没录的票
        # 改了名的票就是已录：重新生成清单把它们去掉（不调识别模型）
        self.rebuild()

    def _extract_unentered(self) -> bool:
        """R-97（用户 2026-12-05）：整批跑完后，把没录进去的 PDF 挪到「子文件夹(n)」，不打乱已录票的凭证号顺序。
        返回是否挪动了文件。只在批处理正常跑完（跑批记录 completed）且当前没在录票时执行。"""
        if self._busy():
            return False
        try:
            import json as _json
            from .. import unentered
            from ..paths import atomic_write_text
            record_file = entrydata.DEFAULT_OUT.parent / "BATCH-RUN.json"
            record = _json.loads(record_file.read_text(encoding="utf-8")) if record_file.is_file() else {}
            rows = entrydata.load() or getattr(self, "rows", {}) or {}
            root = self.window._current_config().invoice_root
            if not root:
                return False
            from ..erp import ledger as _ledger
            try:
                company_name = self.window.company_box.currentText().strip()
            except Exception:
                company_name = ""
            # 前几批录成功、还没改名的票：按已录台账排除，不能当成没录挪走
            entered = unentered.entered_paths(_ledger.load(company=company_name))
            plan, reason = unentered.from_batch(root, record, rows, entered=entered)
            if reason:
                self._log(f"[info] 未录票暂不归类：{reason}")
                return False
            if not plan:
                self._log("[info] 待录文件夹里没有剩下没录的票，不用归类")
                return False
            done = unentered.apply_moves(plan)
        except Exception as exc:
            self._log(f"[warn] 归类未录票失败：{type(exc).__name__}: {exc}")
            return False
        moved = {str(s).lower(): d for s, d, err in done if not err}
        self._log(f"===== 没录进去的票已挪出：{len(moved)}/{len(done)} 张 =====")
        for src, dst, err in done:
            if err:
                self._log(f"  [fail] {src.name}：{err}")
            else:
                self._log(f"  {src.parent.name}/{src.name} → {dst.parent.name}/{dst.name}")
        changed = False
        for row in rows.values():
            new = moved.get(str(row.get("source_pdf") or "").lower())
            if new is not None:
                row["source_pdf"] = str(new)      # 同步录入数据，下次重录附件路径不失效
                changed = True
        if changed and not atomic_write_text(entrydata.DEFAULT_OUT, _json.dumps(rows, ensure_ascii=False, indent=2)):
            self._log("  [warn] 写回录入数据失败，请点「刷新清单」重新生成")
        return bool(moved)

    def _log(self, text: str) -> None:
        self.log.appendPlainText(text)
        bar = getattr(self, "float_bar", None)
        if bar is not None and bar.isVisible():
            bar.update_step(text)
        if self.log_path is not None:
            # E 盘 exFAT 上 open("a") 报 Permission denied，必须走低层追加
            from ..paths import append_text
            append_text(self.log_path, text + "\n")

    def check_duplicates(self) -> None:
        """把本批票号与已录台账比对。

        历史目录只需授权一次：扫过的根目录会记进台账，以后点这个按钮自动增量扫描，
        不再问路径。跨期意义在于——9 月可能已经把 10 月的票录过了。
        """
        from ..erp import ledger as _ledger
        from ..erp import naming_rules as _naming
        from ..erp.history_scan import scan as _scan

        keys = list(getattr(self, "rows", {}) or {})
        if not keys:
            self._log("检查重复：还没有录入数据，请先点「AI 识别」或「刷新清单」")
            return

        # 台账按公司名绑定：用当前选中的公司
        try:
            company_name = self.window.company_box.currentText().strip()
        except Exception:
            company_name = ""
        data = _ledger.load(company=company_name)
        roots = list(data.get("scanned_roots") or [])
        if not roots:
            from PySide6.QtWidgets import QFileDialog
            folder = QFileDialog.getExistingDirectory(
                self, "选择「已录入发票」的历史目录（选一次即可，以后自动记住）")
            if not folder:
                self._log("检查重复：未选择历史目录，已取消")
                return
            roots = [folder]

        self._log(f"检查重复：台账现有 {len(data['entries'])} 条，历史目录 {len(roots)} 个")
        for root in roots:
            try:
                result = _scan([root])
            except Exception as exc:                       # 目录被删/无权限都不该中断检查
                self._log(f"  扫描失败 {root}：{type(exc).__name__}: {exc}")
                continue
            if not result["stats"]["pdfs"]:
                continue
            merged = _ledger.merge_history(result["entries"], [root], company=company_name)
            self._log(f"  {root}")
            self._log(f"    PDF {result['stats']['pdfs']} 个，已录 {result['stats']['entered']}，"
                      f"台账新增 {merged['added']}（共 {merged['total']}）")

        dups = _ledger.check_batch([
            {"invoice_no": k, "supplier_vat": (self.rows[k].get("supplier_vat") or "")}
            for k in keys
        ], company=company_name)
        self._log("")
        # 命名识别情况：认不出来的直接列给用户看，不调模型。
        # 命名格式是使用者自己定的规则，问一句就有；用模型猜反而多一层不确定性
        # （用户 2026-11-19 明确不要 AI 参与这一步）。
        unknown = []
        for key, row in self.rows.items():
            src = Path(row.get("source_pdf") or "")
            if not src.is_file():
                continue
            parsed = _naming.try_parse(src.stem)
            if not parsed or parsed.get("matched_rule") == "fallback":
                unknown.append(src.name)
        if unknown:
            self._log(f"命名识别：{len(unknown)} 个文件没认出来（可在 naming-rules.json 补一条正则）")
            for name in unknown[:5]:
                self._log(f"   {name}")
        if not dups:
            self._log(f"检查结果：{len(keys)} 张票在台账里都没有记录，可以全部录入")
            return
        self._log(f"检查结果：{len(keys)} 张票中 {len(dups)} 张与已录记录相关")
        for item in dups:
            key = item["invoice"]["invoice_no"]
            hit = item["hits"][0]
            tag = "确定重复" if item["level"] == "exact" else "疑似重复"
            self._log(f"  [{tag}] {key} → 历史凭证 {hit.get('voucher_no') or '(无凭证号)'}")
            if hit.get("source_pdf"):
                self._log(f"       {hit['source_pdf']}")
        self._log("提示：确认重复的票请从源目录移走（桌面「重复发票」），避免下次再扫到")

    def normalize_names(self) -> None:
        """把本批 PDF 统一成标准命名。

        目标格式跟使用者习惯走：
        - 有凭证号（已录过）→ `PUR-2026-018787=0909=INV-000153.pdf`
        - 没凭证号（待录）  → `2026-00180 2026-10-07.pdf`
        改名前弹窗确认；改名后同步更新 ERP-ENTRY-DATA.json 的 source_pdf ——
        不同步的话附件步骤会报「路径不存在」（2026-11-19 踩过）。
        """
        import json as _json
        import re as _re
        from PySide6.QtWidgets import QMessageBox
        from ..erp import naming_rules

        def fmt_date(text: str) -> str:
            t = (text or "").strip()
            if _re.fullmatch(r"\d{8}", t):
                return f"{t[:4]}-{t[4:6]}-{t[6:]}"
            return t

        plan: list[tuple[str, Path, Path]] = []
        for key, row in self.rows.items():
            src = Path(row.get("source_pdf") or "")
            if not src.is_file():
                continue
            parsed = naming_rules.try_parse(src.stem) or {}
            invoice = parsed.get("invoice_no") or key
            voucher = parsed.get("voucher_no") or ""
            date = fmt_date(parsed.get("invoice_date") or "")
            if voucher and date:
                target = f"{voucher}={date.replace('-', '')[4:]}={invoice}"
            elif date:
                target = f"{invoice} {date}"
            else:
                continue
            if target == src.stem:
                continue
            plan.append((key, src, src.with_name(target + src.suffix)))

        if not plan:
            self._log("统一文件名：本批 PDF 已是标准命名，无需改动")
            return

        preview = "\n".join(f"{s.name}\n   → {d.name}" for _k, s, d in plan[:8])
        more = f"\n…另有 {len(plan) - 8} 个" if len(plan) > 8 else ""
        answer = QMessageBox.question(
            self, "统一文件名",
            f"有 {len(plan)} 个文件可以改成标准命名：\n\n{preview}{more}\n\n要改吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            self._log("统一文件名：已取消")
            return

        done = 0
        for key, src, dst in plan:
            if dst.exists():
                self._log(f"  [skip] 目标已存在：{dst.name}")
                continue
            try:
                src.rename(dst)
            except OSError as exc:
                self._log(f"  [fail] {src.name}：{exc}")
                continue
            self.rows[key]["source_pdf"] = str(dst)
            done += 1
        self._log(f"统一文件名：已改 {done}/{len(plan)} 个")

        if done:
            # E 盘 exFAT 不能直接覆盖（R-36）；原提示让用户点「从预检报告生成数据」，客户版这个按钮是隐藏的
            from ..paths import atomic_write_text
            out = entrydata.DEFAULT_OUT
            if atomic_write_text(out, _json.dumps(self.rows, ensure_ascii=False, indent=2)):
                self._log(f"  已同步写入 {out.name}（source_pdf 已更新）")
            else:
                self._log("  [warn] 写回录入数据失败，请点「刷新清单」重新生成")

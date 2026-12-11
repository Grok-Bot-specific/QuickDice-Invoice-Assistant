"""Six-page Windows workspace; business logic stays in services/repositories."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from threading import Event
import traceback
from typing import Callable

from PySide6.QtCore import QDate, QObject, QThread, QTimer, Qt, Signal, Slot
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QApplication, QFileDialog, QMainWindow, QSpinBox,
                             QTableWidgetItem, QTreeWidgetItem, QWidget)

from ..demo import create_demo
from ..domain import CompanyConfig, STATUS_LABELS, StockRule, apply_dates
from ..dry_run import DryRunService
from ..errors import ERROR_LABELS, ErrorCode, RecoveryRule
from ..excel import inspect_template
from ..recognition import LocalPdfReader
from ..scanner import PROJECT_ROOT
from ..scanner import validate_output
from ..storage import Store
from .pages import ModernPagesMixin
from .components import ModernLineEdit, ModernComboBox, SecondaryButton, ToggleSwitch, ModernDialog, RuleField, repolish
from .icons import icon
from .tokens import TOKENS as T
from .workflow_controller import WorkflowMixin
from .navigation import Page








class Worker(QObject):
    finished = Signal(object)
    failed = Signal(str)
    # 第三个参数是"正在处理哪个文件 / 什么状态"，让界面能显示具体进度，
    # 而不是只有一个数字（用户 2026-11-20 反馈识别过程完全不可见）。
    progress = Signal(int, int, str)

    def __init__(self, action: Callable):
        super().__init__()
        self.action = action

    def run(self) -> None:
        def emit_progress(done: int, total: int, detail: str = "") -> None:
            # 兼容只传两个参数的旧调用点
            self.progress.emit(int(done), int(total), str(detail or ""))
        try:
            self.finished.emit(self.action(emit_progress))
        except Exception:
            self.failed.emit(traceback.format_exc())


from .fast_export import FastExportMixin

class MainWindow(FastExportMixin,WorkflowMixin,ModernPagesMixin, QMainWindow):
    def __init__(self, store: Store, demo_base: Path | None = None):
        super().__init__()
        self.store = store
        self.service = DryRunService(store)
        self.demo_base = demo_base or PROJECT_ROOT / "demo-workspace"
        self.company_id: int | None = None
        self._loading = False
        self.thread: QThread | None = None
        self.worker: Worker | None = None
        self.stop_event = Event()
        self.task_ids: list[str] = []
        self._task_signature = None
        self._event_signature = None
        from .. import __version__
        self.setWindowTitle(f"QuickDice 录票助手 · v{__version__}")
        self.setMinimumSize(860, 460)
        screen = QApplication.primaryScreen()
        available = screen.availableGeometry() if screen else None
        self.resize(min(1440, available.width() - 40) if available else 1440,
                    min(900, available.height() - 60) if available else 900)
        self._build()
        # 告警通道：全自动流程下使用者不一定在电脑前，需要声音 + 托盘通知 + 远程队列。
        # 托盘图标是 showMessage 的前置条件，没有它系统通知不会出现。
        try:
            from PySide6.QtWidgets import QSystemTrayIcon
            from .alerts import AlertCenter
            self.tray = QSystemTrayIcon(self)
            try:
                from .components import icon as _icon
                self.tray.setIcon(_icon("check"))
            except Exception:
                self.tray.setIcon(self.style().standardIcon(
                    self.style().StandardPixmap.SP_ComputerIcon))
            self.tray.setToolTip("QuickDice 录票助手")
            self.tray.show()
            self.alerts = AlertCenter(self, tray=self.tray, window=self)
        except Exception:
            self.tray = None
            self.alerts = None
        # 快捷键兜底：顶栏按钮一旦被布局挤掉（2026-11-20 实际发生过，整块变 0 宽），
        # 鼠标就点不到任何东西，只能靠键盘。Ctrl+S 重启，Esc 刷新。
        try:
            from PySide6.QtGui import QKeySequence, QShortcut
            self._shortcut_restart = QShortcut(QKeySequence("Ctrl+S"), self)
            self._shortcut_restart.activated.connect(self._restart_app)
            self._shortcut_refresh = QShortcut(QKeySequence("Esc"), self)
            self._shortcut_refresh.activated.connect(self._refresh_app)
            # 识别与录入也走键盘：① 区域的按钮同样会被布局挤掉过（2026-11-20），
            # 键盘通道是不依赖界面的兜底。
            self._shortcut_ai = QShortcut(QKeySequence("Ctrl+I"), self)
            self._shortcut_ai.activated.connect(self._start_ai_recognition)
            self._shortcut_ocr = QShortcut(QKeySequence("Ctrl+O"), self)
            self._shortcut_ocr.activated.connect(self._start_ocr_recognition)
            self._shortcut_entry = QShortcut(QKeySequence("Ctrl+Return"), self)
            self._shortcut_entry.activated.connect(self._start_erp_entry)
            # 录票期间主窗口是最小化的，暂停/终止只能靠键盘或悬浮条。
            # Ctrl+P = 暂停/继续，Ctrl+T = 终止（2026-11-21 用户要求）。
            self._shortcut_pause = QShortcut(QKeySequence("Ctrl+P"), self)
            self._shortcut_pause.activated.connect(self._toggle_pause_entry)
            self._shortcut_stop = QShortcut(QKeySequence("Ctrl+T"), self)
            self._shortcut_stop.activated.connect(self._stop_entry)
        except Exception:
            pass
        if available:
            frame = self.frameGeometry()
            frame.moveCenter(available.center())
            self.move(frame.topLeft())
        self._load_company_history()
        self._init_workflow()
        self.refresh()
        # 启动时窗口还没显示，toast 的父控件 rect 还没定，直接 notify 会算到页面中间
        # （2026-11-20 用户截图：重启后提示跑到表格里）。等窗口画出来再汇报。
        # 1.5s 太晚，用户反馈「界面出来了还要再等一下」；500ms 足够完成首帧布局。
        QTimer.singleShot(500, self._report_pending_alerts)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        # 3s 一次足够：状态变化由操作即时触发，定时器只是兜底。
        # 原来 1.5s 一次会让大表格反复重排，看起来像「一直在加载」。
        self.timer.start(3000)









    def _report_pending_alerts(self) -> None:
        """启动时汇报上次没处理完的告警。

        全自动流程可能在夜间跑完就停了，人第二天开机第一件事应该是知道
        "昨天有几张票等我"，而不是自己去翻异常页。
        """
        try:
            from ..paths import DATA_DIR
            from .alerts import Level, prune_queue
            queue = DATA_DIR / "alerts" / "pending.jsonl"
            if not queue.is_file():
                return
            # 用户 2026-11-23：告警要实时。先按当前发票路径与真实状态清掉过期 / 已处理的，再汇报
            invoice_root = ""
            try:
                invoice_root = self.store.config(self.company_id).invoice_root
            except Exception:
                field = getattr(self, "path_inputs", {}).get("invoice_root")
                invoice_root = field.text() if field is not None else ""
            items = prune_queue(queue, invoice_root or None)
            if not items:
                return
            urgent = sum(1 for item in items if "人工介入" in str(item.get("level")))
            message = f"还有 {len(items)} 条告警没处理"
            if urgent:
                message += f"，其中 {urgent} 条需人工介入"
            if getattr(self, "toast", None) is not None:
                self.toast.notify(message)
            if self.alerts is not None and urgent:
                # 只提醒一次，不进入升级 / 外发队列：原来它 30 分钟后会把自己写进队列，下次启动又被算成一条，越滚越多
                self.alerts._notify(Level.URGENT, "有未处理的告警", message)
        except Exception:
            pass

    def _load_company_history(self, selected: int | None = None) -> None:
        self._loading = True
        self.company_box.clear()
        for company in self.store.companies():
            self.company_box.addItem(company["name"], company["id"])
        if selected is not None:
            self.company_box.setCurrentIndex(self.company_box.findData(selected))
        else:
            # 原来这里是 setCurrentIndex(-1)，等于启动后不选中任何公司。
            # 后果：company_box.currentText() 为空 → 账套校验恒判"尚未选择公司"
            # → 「开始录入」永远灰着，用户点不了（2026-11-20 实测）。
            # 默认选中第一个（公司列表按使用频率排的话就是最常用的那个）。
            self.company_box.setCurrentIndex(0 if self.company_box.count() else -1)
        self._loading = False

    def _activate_company(self, *_args) -> None:
        if self._loading or self.thread is not None:
            return
        if hasattr(self, 'invoice_review') and self.invoice_review.process is not None:
            return
        if hasattr(self,'model_center') and self.model_center.process is not None:return
        name = self.company_box.currentText().strip()
        if not name:
            return
        if hasattr(self, 'invoice_review') and self.invoice_review.has_unsaved:
            self._error('请先保存或放弃发票审核中的人工修正，再切换公司。')
            return
        try:
            if self.company_id is not None:
                old = next((c for c in self.store.companies() if c["id"] == self.company_id), None)
                if old and old["name"].casefold() == name.casefold():
                    return
                self._save_config(silent=True)
                # Do not silently lose edits when the user switches company.
                self._persist_stock()
                self._persist_recovery()
            self.company_id = self.store.company(name)
            self._load_company_history(self.company_id)
            self._load_config()
            self.company_save.morph_to("check")
            QTimer.singleShot(1400,lambda:self.company_save.morph_to("arrow"))
        except Exception as exc:
            self._error(str(exc))

    def _require_company(self) -> int:
        self._activate_company()
        if self.company_id is None:
            raise ValueError("请先输入并添加公司名称")
        current = next(c for c in self.store.companies() if c["id"] == self.company_id)
        if current["name"].casefold() != self.company_box.currentText().strip().casefold():
            raise ValueError("公司切换未完成，请先修正上一家公司的配置")
        return self.company_id

    def _target_month(self) -> str:
        """目标月份来自「年」「月」两个输入框；非法输入回落到当前年月。"""
        today = QDate.currentDate()
        try:
            year = int((self.target_year.text() or "").strip() or today.year())
        except (ValueError, AttributeError):
            year = today.year()
        try:
            month = int((self.target_month_input.text() or "").strip() or today.month())
        except (ValueError, AttributeError):
            month = today.month()
        if not 2000 <= year <= 2100:
            year = today.year()
        if not 1 <= month <= 12:
            month = today.month()
        return f"{year:04d}-{month:02d}"

    def _current_config(self) -> CompanyConfig:
        config = self.store.config(self.company_id) if self.company_id else CompanyConfig()
        for key, entry in self.path_inputs.items():
            setattr(config, key, entry.text().strip())
        config.template_path = self.template_input.text().strip()
        config.period = self.period.currentText()
        config.target_month = self._target_month()
        if hasattr(self, "auto_authorize"):
            config.auto_authorize_recognition = self.auto_authorize.isChecked()
        if hasattr(self, "use_cost_center"):
            config.use_cost_center = self.use_cost_center.isChecked()
        config.entry_order_desc = bool(getattr(self, "entry_order_desc", False))
        if self.company_id and self.company_vat_input.isEnabled():
            config.company_vat = self.company_vat_input.text().strip()
        config.validate()
        return config

    def _save_config(self, _checked=False, *, silent=False) -> bool:
        try:
            company_id = self.company_id if silent else self._require_company()
            if company_id:
                config=self._current_config()
                if hasattr(self,'folder_setup') and not self.folder_setup.matches():
                    prior=self.store.config(company_id)
                    for key in self.path_inputs:setattr(config,key,getattr(prior,key))
                self.store.save_config(company_id, config)
                if not silent:
                    self.statusBar().showMessage("公司配置已保存", 5000)
                    self.toast.notify("公司配置已保存")
            return True
        except Exception as exc:
            if silent:
                raise
            self._error(str(exc))
            return False

    def _load_config(self) -> None:
        config = self.store.config(self.company_id)
        for key, entry in self.path_inputs.items():
            entry.setText(getattr(config, key))
        draft=self.ui_state.get('draft_paths',self.company_id) if hasattr(self,'ui_state') else None
        if draft:
            for key,entry in self.path_inputs.items():entry.setText(draft.get(key,entry.text()))
        # 长路径默认显示开头，别把盘符和根目录滚出视野
        for entry in self.path_inputs.values():
            entry.setCursorPosition(0)
        self.template_input.setText(config.template_path)
        self.template_input.setCursorPosition(0)
        self.period.setCurrentText(config.period)
        if hasattr(self, "auto_authorize"):
            self.auto_authorize.blockSignals(True)
            self.auto_authorize.setChecked(bool(getattr(config, "auto_authorize_recognition", False)))
            self.auto_authorize.blockSignals(False)
        if hasattr(self, "use_cost_center"):
            self.use_cost_center.blockSignals(True)
            self.use_cost_center.setChecked(bool(getattr(config, "use_cost_center", True)))
            self.use_cost_center.blockSignals(False)
        self.company_vat_input.setText(config.company_vat or "")
        self.company_vat_input.setEnabled(True)
        self.entry_order_desc = bool(getattr(config, "entry_order_desc", False))
        if hasattr(self, "_apply_invoice_order"):
            self._apply_invoice_order()
        try:
            year, month = config.target_month.split("-")
            year, month = int(year), int(month)
            # 年份护栏：配置里出现离当前年份超过 1 年的目标月，会把整批票期改到那一年，
            # 属于危险值（实测出现过 2020-10）。这里纠正回当前年并提示。
            current_year = QDate.currentDate().year()
            if abs(year - current_year) > 1:
                year = current_year
                if hasattr(self, "toast"):
                    self.toast.notify(
                        f"目标月份年份异常（{config.target_month}），已按 {current_year} 年处理")
            self.target_year.setText(str(year))
            self.target_month_input.setText(f"{month:02d}")
        except (ValueError, AttributeError):
            today = QDate.currentDate()
            self.target_year.setText(str(today.year()))
            self.target_month_input.setText(f"{today.month():02d}")
        self._populate_stock()
        self._refresh_directory_states()
        self._populate_recovery()
        self._preview_dates()
        self._task_signature = self._event_signature = None
        # 总控制台已并入 ERP 页，这些明细控件不一定存在
        for name in ("task_detail", "pdf_detail"):
            widget = getattr(self, name, None)
            if widget is not None:
                widget.clear()
        if hasattr(self, "reference_detail"):
            self.reference_detail.clear()
        if hasattr(self, "reference_summary"):
            self.reference_summary.setText('供应商 / 购买账户 / 成本中心：尚未检查当前公司资料')
        if hasattr(self, 'invoice_review'):
            self.invoice_review.company_changed()
        self.template_status.setText("生成新工作簿，模板数据行不会导入。")
        if hasattr(self,'folder_setup'):
            self.folder_setup.reset();self.ui_state.put('last_company',self.company_id)
        else:self._validate_paths()
        if hasattr(self,"log_detail"):
            self.log_detail.clear()
            self.issue_detail.clear()
            self.reference_detail.hide()
        self.refresh()

    def _browse_directory(self, key: str) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择目录", self.path_inputs[key].text() or str(PROJECT_ROOT))
        if path:
            self.path_inputs[key].setText(path)
            self._persist_paths()

    def _persist_paths(self) -> None:
        if hasattr(self,'folder_setup'):
            self.folder_setup.schedule();return
        self._validate_paths()
        if self.company_id is not None and not self._loading and self.thread is None:
            try:
                self._save_config(silent=True)
            except ValueError as exc:
                self._error(str(exc))

    def _copy_path(self, key: str) -> None:
        value = self.path_inputs[key].text().strip()
        if not value:
            self._error("请先选择目录，再复制路径")
            return
        QApplication.clipboard().setText(value)
        control = self.copy_buttons.get(key)
        if control is not None:
            control.morph_to("check")
            QTimer.singleShot(1400, lambda: control.morph_to("copy"))
        self.toast.notify("路径已复制到剪贴板")

    @staticmethod
    def filesystem_of(path) -> str:
        """返回盘符的文件系统名（NTFS / exFAT / FAT32…）；取不到返回空串。"""
        try:
            import ctypes
            from pathlib import Path as _P
            root = _P(path).anchor or "C:////"
            name = ctypes.create_unicode_buffer(32)
            ok = ctypes.windll.kernel32.GetVolumeInformationW(
                ctypes.c_wchar_p(root), None, 0, None, None, None, name, 32)
            return name.value if ok else ""
        except Exception:
            return ""

    def _refresh_directory_states(self) -> None:
        """三个目录卡下的状态行：客户一眼看出目录对不对、里面有多少东西。

        路径没变就复用上次结果，避免每次切公司都递归扫一遍发票目录。
        """
        states = getattr(self, "directory_state", {})
        if not states:
            return
        cache = getattr(self, "_dir_state_cache", None)
        if cache is None:
            cache = self._dir_state_cache = {}
        invoice = self.path_inputs.get("invoice_root")
        if invoice is not None and "invoice_root" in states:
            root = Path(invoice.text().strip())
            if not str(root).strip():
                states["invoice_root"].setText("未选择目录")
            elif not root.is_dir():
                states["invoice_root"].setText("目录不存在")
            else:
                cached = cache.get("invoice_root")
                if cached and cached[0] == str(root):
                    states["invoice_root"].setText(cached[1])
                else:
                    try:
                        count = 0
                        for _ in root.rglob("*.pdf"):
                            count += 1
                            if count > 2000:
                                break
                        label = f"{count}{'+' if count > 2000 else ''} 个 PDF"
                    except OSError:
                        label = "目录不可读"
                    cache["invoice_root"] = (str(root), label)
                    states["invoice_root"].setText(label)
        reference = self.path_inputs.get("reference_root")
        if reference is not None and "reference_root" in states:
            root = Path(reference.text().strip())
            if not str(root).strip():
                states["reference_root"].setText("未选择目录")
            elif not root.is_dir():
                states["reference_root"].setText("目录不存在")
            else:
                try:
                    books = [f for f in root.iterdir() if f.suffix.lower() in (".xlsx", ".xls", ".csv")]
                    states["reference_root"].setText(
                        f"{len(books)} 个台账文件" if books else "未找到台账文件")
                except OSError:
                    states["reference_root"].setText("目录不可读")
        if "output_root" in states:
            entry = self.path_inputs.get("output_root")
            value = entry.text().strip() if entry is not None else ""
            if not value:
                states["output_root"].setText("未选择目录")
            else:
                fs = self.filesystem_of(value)
                if fs.lower() == "exfat":
                    states["output_root"].setText("不可写 · exFAT")
                elif Path(value).is_dir():
                    states["output_root"].setText(f"可写 · {fs or '本地盘'}")
                else:
                    states["output_root"].setText("可写 · 运行时创建")

    def _validate_paths(self) -> None:
        if not hasattr(self,"path_status"):
            return
        for key, control in self.path_inputs.items():
            value = control.text().strip()
            state, message = "neutral", "未校验"
            if value:
                path = Path(value)
                if key == "output_root":
                    try:
                        root = self.path_inputs["invoice_root"].text().strip()
                        reference = self.path_inputs["reference_root"].text().strip()
                        validate_output(path, Path(root) if root else PROJECT_ROOT/"Sample-Invoices",
                                        Path(reference) if reference else None)
                        state,message = "success", "已校验 · 可写" if path.is_dir() else "已校验 · 运行时创建"
                    except ValueError:
                        state,message = "error", "目录重叠"
                    if state == "success":
                        fs = self.filesystem_of(path)
                        if fs.lower() == "exfat":
                            state, message = "error", "不可写 · exFAT"
                else:
                    state,message = ("success","已校验") if path.is_dir() else ("error","不可写 · 目录不存在")
            self.path_status[key].set_status(message,state)
            control.set_validation(state if state in {"success","error"} else "",message)
        self._refresh_directory_states()
        if hasattr(self,"mirror_hint"):
            self.mirror_hint.setText("镜像关系：原始根目录 / 相对路径 / 发票.pdf  →  分析目录 / company-ID / DRY-RUN-批次 / 相同相对路径 / 发票.pdf.dryrun.xlsx")

    def _browse_template(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择 QuickDice 模板", str(PROJECT_ROOT / "Excel-Template"), "Excel (*.xlsx)")
        if path:
            self.template_input.setText(path)

    def _check_references(self) -> None:
        from ..references import load_references
        try:
            self._require_company()
            bundle = load_references(Path(self.path_inputs["reference_root"].text()))
            self.reference_detail.setPlainText(json.dumps({"Cost Centers": len(bundle.cost_centers),
                "Purchase Accounts": len(bundle.purchase_accounts), "Suppliers": len(bundle.suppliers),
                "提示": bundle.warnings, "匹配策略": "精确匹配（忽略大小写/多余空白）；未匹配或重名须人工复核"}, ensure_ascii=False, indent=2))
            self.reference_summary.setText(f'供应商 {len(bundle.suppliers)} · 购买账户 {len(bundle.purchase_accounts)} · 成本中心 {len(bundle.cost_centers)}'+(' · 有资料需要检查' if bundle.warnings else ' · 资料格式检查完成'))
            self.toast.notify("参考资料检查完成" if not bundle.warnings else "参考资料有缺失或表头错误，请查看检查结果", "success" if not bundle.warnings else "warning")
        except Exception as exc:
            self._error(str(exc))

    def _preview_dates(self, *_args) -> None:
        if not hasattr(self, "date_preview"):
            return
        try:
            result = apply_dates(self.original_date.date().toPython(), self.period.currentText(), self._target_month())
            self.date_preview.setRowCount(5)
            original = self.original_date.date().toString("yyyy-MM-dd")
            changed = 0
            for row, (name, value) in enumerate(result.to_dict().items()):
                modified = value != original
                changed += int(modified)
                for col, text in enumerate([name.replace("_", " ").title(), original, value, "调整到目标月首日" if modified else "保留原日期"]):
                    item = QTableWidgetItem(text)
                    if modified and col >= 2:
                        item.setForeground(QColor(T.primary))
                    self.date_preview.setItem(row,col,item)
            self.date_summary.setText(f"{changed} 个日期调整 · {5-changed} 个保持原日期")
        except ValueError:
            pass

    def _inspect_pdf(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择 PDF（仅本地只读）", str(PROJECT_ROOT / "Sample-Invoices"), "PDF (*.pdf *.PDF)")
        if path:
            def action(_progress):
                result = LocalPdfReader().extract(Path(path))
                return f"本地读取：{Path(path).name}\n页数：{result.pages}\n需要 OCR/人工复核：{result.needs_ocr}\n未提取财务字段。以下为本地原始文本（最多 6000 字）：\n\n{result.text[:6000]}"
            self._start_job(action, lambda result: self.pdf_detail.setPlainText(result))

    def _validate_template(self) -> None:
        try:
            text = self.template_input.text().strip()
            if not text:
                self.template_status.setText("使用内置 17 列契约；商品从第 2 行开始，其余 10 列为空。")
                self.template_status.setProperty("tone","success")
                repolish(self.template_status)
                return
            result = inspect_template(Path(text))
            self.template_status.setText(f"验证通过：{result['sheet']}，17 列，原表 {result['source_rows']} 行。仅使用标题，原数据行全部忽略。")
            self.template_status.setProperty("tone","success")
            repolish(self.template_status)
            self.template_input.set_validation("success","模板标题验证通过")
        except Exception as exc:
            self.template_status.setText(str(exc))
            self.template_status.setProperty("tone","error")
            repolish(self.template_status)
            self.template_input.set_validation("error",str(exc))
            # 列映射表已从客户界面移除，只保留错误提示与输入框定位
            self._error(str(exc))

    def _populate_stock(self) -> None:
        rules = self.store.stock_rules(self.company_id)
        # Hide replaced editors immediately; Qt defers their destruction until the
        # next event loop turn, which can otherwise paint stale controls after CRUD.
        for row in range(self.stock_table.rowCount()):
            for column in range(self.stock_table.columnCount()):
                widget = self.stock_table.cellWidget(row, column)
                if widget:
                    widget.hide()
        self.stock_table.clearContents()
        self.stock_table.setRowCount(len(rules))
        selected_group = self.simulated_group.currentText()
        self.simulated_group.clear()
        self.simulated_group.addItems([r["name"] for r in rules])
        if selected_group:
            self.simulated_group.setCurrentText(selected_group)
        for row, rule in enumerate(rules):
            self.stock_table.setItem(row, 0, QTableWidgetItem(rule["name"]))
            self.stock_table.item(row, 0).setToolTip(rule["name"])
            toggle = ToggleSwitch(bool(rule["enabled"]))
            toggle.setProperty("group",rule["name"])
            toggle.setAccessibleName(f"{rule['name']} 启用原分组")
            toggle.toggled.connect(lambda checked, r=row: self._stock_toggle(r, checked))
            self.stock_table.setCellWidget(row, 1, toggle)
            replacement = ModernComboBox()
            replacement.addItems([""] + [r["name"] for r in rules if r["name"] != rule["name"]])
            replacement.setCurrentText(rule["replacement"])
            self.stock_table.setCellWidget(row, 2, RuleField(replacement))
            start = ModernLineEdit(rule["start_code"])
            start.setPlaceholderText("例如 GS0001")
            start.setReadOnly(False)
            start.setClearButtonEnabled(False)
            start.setCursorPosition(0)
            start.setToolTip(f"{rule['start_code']} · 当前 v{rule['version']}；可编辑未来起点。先预览/校验再保存，历史预约不改号。")
            self.stock_table.setCellWidget(row, 3, RuleField(start))
            delete = SecondaryButton("删除")
            delete.setAccessibleName(f"删除分组 {rule['name']}")
            delete.setToolTip("删除当前公司配置；历史编号保留，可新增同名分组恢复")
            delete.clicked.connect(lambda checked=False, name=rule["name"]: self._delete_group(name))
            self.stock_table.setCellWidget(row, 4, delete)
            self._stock_toggle(row, bool(rule["enabled"]))
        if hasattr(self, "stock_summary"):
            self.stock_summary.setText(f"{len(rules)} 个分组 · {sum(bool(r['enabled']) for r in rules)} 个启用")
            self.stock_table.filter_text(self.stock_search.text(), [0])
            self.stock_table.set_empty_text("暂无分组，请在上方输入名称并新增分组")

    def _stock_toggle(self, row: int, enabled: bool) -> None:
        for column in (2, 3):
            control = self.stock_table.cellWidget(row, column)
            if control:
                control.setEnabled(not enabled)
                control.set_mode(not enabled)
                if enabled:
                    control.setToolTip("原分组已启用，无需替代分组或 GSCode")
            item = self.stock_table.item(row,column)
            if item is None:
                item = QTableWidgetItem()
                item.setForeground(QColor(T.disabled))
                self.stock_table.setItem(row,column,item)
            item.setText("—" if enabled else "")


    def _current_stock_rules(self) -> list[StockRule]:
        return [StockRule(self.stock_table.item(row, 0).text(),
                           self.stock_table.cellWidget(row, 1).isChecked(),
                           self.stock_table.cellWidget(row, 2).currentText(),
                           self.stock_table.cellWidget(row, 3).text().strip())
                 for row in range(self.stock_table.rowCount())]

    def _persist_stock(self) -> None:
        if self.company_id is not None:
            self._apply_stock_rules(self._current_stock_rules())

    def _apply_stock_rules(self,rules,remove_missing=False):
        changes=self.store.preview_stock_rules(self.company_id,rules)
        historical=[c for c in changes if c['history']]
        if historical and not ModernDialog.confirm(self,'启用未来编号版本','\n'.join(f"{c['name']}：{c['old']} → {c['start']}（v{c['version']}）" for c in historical)+'\n仅影响未来商品；旧预约不改号、不回收。','保存未来起点'):raise ValueError('已取消，未修改编号规则')
        self.store.save_stock_rules(self.company_id,rules,remove_missing=remove_missing)

    def _delete_group(self, name: str) -> None:
        try:
            self._require_company()
            rules = self._current_stock_rules()
            dependents = [r.name for r in rules if not r.enabled and r.replacement == name and r.name != name]
            if dependents:
                raise ValueError(f"{name} 被 {', '.join(dependents)} 用作替代分组，请先调整这些规则后再删除")
            if not ModernDialog.confirm(self,'移除 Stock Group',f'从当前公司配置移除 {name}？历史编号、预约和旧发票记录将保留；重新添加同名分组时连续编号。','确认移除'):return
            self._apply_stock_rules([r for r in rules if r.name != name], remove_missing=True)
            self._populate_stock()
            self.toast.notify(f"已删除 {name}；历史编号保留，可输入同名分组恢复")
        except Exception as exc:
            self._error(str(exc))

    def _save_stock(self) -> None:
        try:
            self._require_company()
            self._persist_stock()
            self._populate_stock()
            self.statusBar().showMessage("分组规则已保存", 5000)
            self.toast.notify("当前公司的 Stock Group 规则已保存")
        except Exception as exc:
            self._error(str(exc))

    def _add_group(self) -> None:
        try:
            self._require_company()
            name = self.new_group.text().strip()
            if not name:
                raise ValueError("请输入自定义分组名称")
            if any(r.name.casefold() == name.casefold() for r in self._current_stock_rules()):
                raise ValueError("Stock Group 名称不能重复")
            self._persist_stock()
            rules = [StockRule(r["name"], bool(r["enabled"]), r["replacement"], r["start_code"])
                     for r in self.store.stock_rules(self.company_id)]
            previous = self.store.archived_stock_rule(self.company_id, name)
            if previous:
                name = previous["name"]
                enabled = bool(previous["enabled"]) or not any(r.enabled and r.name == previous["replacement"] for r in rules)
                rules.append(StockRule(name, enabled, previous["replacement"] if not enabled else "", previous["start_code"]))
            else:
                rules.append(StockRule(name))
            self.store.save_stock_rules(self.company_id, rules)
            self.new_group.clear()
            self._populate_stock()
        except Exception as exc:
            self._error(str(exc))

    def _populate_recovery(self) -> None:
        rules = self.store.recovery_rules(self.company_id)
        self.error_table.setRowCount(len(rules))
        for row, rule in enumerate(rules):
            item = QTableWidgetItem(ERROR_LABELS[ErrorCode(rule.code)])
            item.setData(Qt.ItemDataRole.UserRole, rule.code)
            self.error_table.setItem(row, 0, item)
            enabled = ModernComboBox()
            enabled.addItems(["启用", "停用"])
            enabled.setCurrentIndex(0 if rule.enabled else 1)
            self.error_table.setCellWidget(row, 1, enabled)
            strategy = ModernComboBox()
            for text, value in [("暂停", "pause"), ("人工复核", "manual"), ("模拟重试", "retry_simulated")]:
                strategy.addItem(text, value)
            strategy.setCurrentIndex(strategy.findData(rule.strategy))
            if rule.code in {ErrorCode.SAVE_UNCLEAR, ErrorCode.DUPLICATE_INVOICE, ErrorCode.UNKNOWN}:
                strategy.removeItem(strategy.findData("retry_simulated"))
            self.error_table.setCellWidget(row, 2, strategy)
            retries = QSpinBox()
            retries.setRange(0, 3)
            retries.setValue(rule.max_retries)
            self.error_table.setCellWidget(row, 3, retries)
            retries.setEnabled(rule.strategy == "retry_simulated" and rule.enabled)
            strategy.currentIndexChanged.connect(lambda _index,s=strategy,e=enabled,r=retries: r.setEnabled(s.currentData()=="retry_simulated" and e.currentIndex()==0))
            enabled.currentIndexChanged.connect(lambda _index,s=strategy,e=enabled,r=retries: r.setEnabled(s.currentData()=="retry_simulated" and e.currentIndex()==0))

    def _persist_recovery(self) -> None:
        if self.company_id is not None:
            rules = [RecoveryRule(self.error_table.item(row, 0).data(Qt.ItemDataRole.UserRole),
                                  self.error_table.cellWidget(row, 2).currentData(),
                                  self.error_table.cellWidget(row, 3).value(),
                                  self.error_table.cellWidget(row, 1).currentIndex() == 0)
                     for row in range(self.error_table.rowCount())]
            self.store.save_recovery_rules(self.company_id, rules)

    def _save_recovery(self) -> None:
        try:
            self._require_company()
            self._persist_recovery()
            self.statusBar().showMessage("模拟异常处理规则已保存", 5000)
            self.toast.notify("模拟异常处理规则已保存")
        except Exception as exc:
            self._error(str(exc))

    def _scan(self) -> None:
        try:
            company_id = self._require_company()
            if not self._save_config():
                return
            config = self._current_config()
            def done(result):
                message = f"扫描发现 {result['found']} 个 PDF，新增 {result['added']} 个任务。"
                self.result_label.setText(message)
                self.statusBar().showMessage(message, 8000)
                if hasattr(self, "toast"):
                    self.toast.notify(message)
            self._start_job(lambda _: self.service.scan(company_id, config), done)
        except Exception as exc:
            self._error(str(exc))

    def _run(self) -> None:
        try:
            company_id = self._require_company()
            if not self._save_config():
                return
            self._persist_stock()
            self._persist_recovery()
            config = self._current_config()
            original = self.original_date.date().toPython()
            group = self.simulated_group.currentText()
            injected = self.inject_error.currentData()
            self.stop_event.clear()
            self._start_job(lambda progress: self.service.run(company_id, config, original_date=original,
                            stock_group=group, inject_error=injected, stop=self.stop_event, progress=progress),
                            lambda result: self.result_label.setText(f"模拟完成 {result['completed']} 项，暂停 {result['paused']} 项。未保存真实凭证。"))
        except Exception as exc:
            self._error(str(exc))

    def _stop(self) -> None:
        self.stop_event.set()
        self.statusBar().showMessage("将在当前发票模拟结束后暂停，剩余任务保留在队列")

    def _demo(self) -> None:
        try:
            if self.company_id:
                self._save_config(silent=True)
                self._persist_stock()
                self._persist_recovery()
            company_id, _ = create_demo(self.demo_base, self.store)
            self.company_id = company_id
            self._load_company_history(company_id)
            self._load_config()
            self.original_date.setDate(QDate(2026, 9, 15))
            self.result_label.setText("已载入 DEMO 演示公司：3 张合成 PDF。先扫描，再开始 Dry Run。")
            self.nav.setCurrentRow(Page.DASHBOARD)
        except Exception as exc:
            self._error(str(exc))

    def _manual_requeue(self) -> None:
        if self.thread:
            return
        try:
            row = self.issues_table.currentRow()
            selected_id = self.error_task_ids[row] if 0 <= row < len(getattr(self,"error_task_ids",[])) else None
            queue_row = self.queue.currentRow()
            if selected_id is None and 0 <= queue_row < len(self.task_ids):
                selected_id = self.task_ids[queue_row]
            if selected_id is None:
                raise ValueError("请先在总控制台选择暂停任务")
            task = self.store.task(selected_id)
            if task["status"] not in {"PAUSED","ERROR"}:
                raise ValueError("此任务不能重新排队；重复文件须另行复核")
            if task["error_code"] in {ErrorCode.SAVE_UNCLEAR,ErrorCode.DUPLICATE_INVOICE,ErrorCode.UNKNOWN}:
                if not ModernDialog.confirm(self,"确认已完成人工核实",f"发票：{Path(task['source']).name}\n异常：{ERROR_LABELS.get(task['error_code'],task['error_code'])}\n\n确认后仅重新排入模拟队列，不执行真实 ERP 保存。"):
                    return
            if not self.service.recover(selected_id, manual=True):
                raise ValueError("此任务不能重新排队；重复文件须另行复核")
            self.toast.notify("已重新排入模拟队列")
            self.refresh()
        except Exception as exc:
            self._error(str(exc))

    def _start_job(self, action: Callable, done: Callable) -> None:
        if hasattr(self,'model_center') and self.model_center.process is not None:
            self._error('请先完成或取消模型测试');return
        if self.thread is not None:
            return
        self._last_job_failed = False
        self._set_busy(True)
        self.thread = QThread(self)
        self.worker = Worker(action)
        self._job_done = done
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.progress.connect(self._progress)
        self.worker.finished.connect(self._job_result)
        self.worker.failed.connect(self._job_error)
        self.worker.finished.connect(self.thread.quit)
        self.worker.failed.connect(self.thread.quit)
        self.worker.finished.connect(self.worker.deleteLater)
        self.worker.failed.connect(self.worker.deleteLater)
        self.thread.finished.connect(self._job_finished)
        self.thread.start()

    @Slot(object)
    def _job_result(self, result) -> None:
        self._job_done(result)

    @Slot(int, int)
    def _progress(self, current: int, total: int, detail: str = "") -> None:
        self.progress_bar.setRange(0, max(total, 1))
        self.progress_bar.setValue(current)
        if detail:
            self.task_progress_label.setText(f"{current} / {total} · {detail}")
        else:
            self.task_progress_label.setText(f"{current} / {total}")
        # 把进度同步到 ERP 录入页：用户是在那里点的识别，不该让他切回配置页才看得到
        for page in self.page_widgets:
            for child in page.findChildren(QWidget):
                if hasattr(child, "update_progress"):
                    try:
                        child.update_progress(current, total, detail)
                    except Exception:
                        pass
        self.refresh()

    @Slot(str)
    def _job_error(self, details: str) -> None:
        self._last_job_failed = True
        self.store.log(self.company_id, details, "ERROR", "LOCAL_WORKER")
        self._error(details.strip().splitlines()[-1])

    @Slot()
    def _job_finished(self) -> None:
        thread = self.thread
        if thread:
            # finished is emitted before native thread-local cleanup completes.
            thread.wait()
        self.thread = None
        self.worker = None
        if thread:
            thread.deleteLater()
        self._set_busy(False)
        self.run_button.set_state("error" if getattr(self,"_last_job_failed",False) else "success")
        self.toast.notify("本地任务执行失败，请查看日志" if getattr(self,"_last_job_failed",False) else "本地后台任务已结束", "error" if getattr(self,"_last_job_failed",False) else "success")
        if self.company_id:
            self._populate_stock()
        self.refresh()
        if hasattr(self,'folder_setup'):self.folder_setup.schedule()
        if getattr(self,'_pending_fast',None):QTimer.singleShot(0,self._authorize_fast_batch)
        if getattr(self,'_pending_local_start',False):
            self._pending_local_start=False
            if not getattr(self,'_last_job_failed',False):QTimer.singleShot(0,self._launch_local_batch)

    def _refresh_header(self) -> None:
        """顶栏三要素：账套名、队列状态、ERP 版本指纹。"""
        if not hasattr(self, "account_label"):
            return
        from .erp_account_guard import check
        import re as _re
        name = self.company_box.currentText().strip() if hasattr(self, "company_box") else ""
        result = check(name)
        tone = "success" if result.ok else ("warning" if result.erp_name else "neutral")
        self.account_label.setText(result.label)
        self.account_label.setToolTip(result.detail)
        self.account_label.setMaximumWidth(230)
        self.account_label.setWordWrap(False)
        if hasattr(self, "account_dot"):
            self.account_dot.setProperty("tone", "" if result.ok else ("error" if result.erp_name else "warning"))
            self.account_dot.style().unpolish(self.account_dot)
            self.account_dot.style().polish(self.account_dot)
        busy = getattr(self, "thread", None) is not None
        stopped = bool(getattr(self, "stop_event", None) is not None and
                       getattr(self.stop_event, "is_set", lambda: False)())
        queue_text = "运行中" if busy and not stopped else ("已暂停" if stopped else "就绪")
        if hasattr(self, "queue_state_label"):
            self.queue_state_label.setText(queue_text)
            self.queue_state_label.setToolTip(f"队列状态：{queue_text}")
        title = ""
        try:
            from .erp_account_guard import read_erp_title
            title = read_erp_title()
        except Exception:
            title = ""
        version = _re.search(r"V-?\d+(?:\.\d+){2,3}", title)
        if hasattr(self, "erp_version_label"):
            self.erp_version_label.setText(version.group(0) if version else "")
            self.erp_version_label.setVisible(bool(version))

    def _set_busy(self, busy: bool) -> None:
        for widget in [self.company_box, self.company_save, self.scan_button, self.run_button, self.demo_button]:
            widget.setEnabled(not busy)
        # 不再整页禁用：识别要跑几分钟，页面全灰会让人以为程序卡死，
        # 也看不到进度、点不了停止（2026-11-20 用户反馈"卡住、没有任何反馈"）。
        # 只禁用会引发批次冲突的配置入口，其它页保持可看可用。
        self.page_widgets[Page.CONFIG].setEnabled(not busy)
        self.stop_button.setEnabled(busy)
        if busy:
            self.run_button.set_state("loading")
        self.statusBar().showMessage("后台执行本地任务…" if busy else "本地任务已结束")
        if hasattr(self, "lock_hint"):
            self.lock_hint.setVisible(busy)
        self._refresh_header()

    def refresh(self) -> None:
        tasks = self.store.tasks(self.company_id) if self.company_id else []
        completed = sum(t["status"] == "SIMULATED" for t in tasks)
        pending = sum(t["status"] in {"QUEUED", "RUNNING", "RECOVERING"} for t in tasks)
        exceptional = len(tasks) - completed - pending
        percentage = f"{round(completed / len(tasks) * 100)}%" if tasks else "0%"
        # 总控制台已并入 ERP 页：没有 KPI 卡片时直接跳过这段同步
        if hasattr(self, "kpis"):
            for widget, value in zip(self.kpis, [len(tasks), pending, completed, exceptional, percentage]):
                widget.setText(str(value))
        if hasattr(self, "current_task"):
            active = next((t for t in tasks if t["status"] in {"RUNNING", "RECOVERING"}), None)
            next_task = next((t for t in tasks if t["status"] == "QUEUED"), None)
            shown = active or next_task
            self.current_task.setText(Path(shown["source"]).name if shown else "本批模拟已结束" if tasks else "等待扫描")
            self.current_task.setToolTip(shown["relative_path"] if shown else "")
            self.task_progress_label.setText(f"{completed} / {len(tasks)}")
            issue = next((t for t in reversed(tasks) if t["error_code"]), None)
            self.recent_exception.setText("最近异常：" + (ERROR_LABELS.get(issue["error_code"], issue["error_code"]) if issue else "暂无"))
            if self.thread is None:
                self.progress_bar.setRange(0, max(len(tasks), 1))
                self.progress_bar.setValue(completed)
        if not hasattr(self, "queue"):
            return
        signature = [(t["id"], t["status"], t["retries"], t["error_code"]) for t in tasks]
        if signature != self._task_signature:
            selected = self.task_ids[self.queue.currentRow()] if 0 <= self.queue.currentRow() < len(self.task_ids) else None
            self._task_signature = signature
            self.task_ids = [t["id"] for t in tasks]
            self.queue.setRowCount(len(tasks))
            for row, task in enumerate(tasks):
                values = [task["relative_path"], task["cost_center"], STATUS_LABELS[task["status"]],
                          ERROR_LABELS.get(task["error_code"], task["error_code"]), str(task["retries"])]
                for col, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    item.setToolTip(value)
                    if task["status"] in {"PAUSED", "DUPLICATE", "ERROR"}:
                        item.setForeground(QColor("#ad613d"))
                    self.queue.setItem(row, col, item)
            if selected in self.task_ids:
                self.queue.selectRow(self.task_ids.index(selected))
            self._show_task()
            self._filter_queue()
            self._update_folder_tree(tasks)
        self._refresh_issues(tasks)
        self.refresh_logs()
        self._refresh_workspace()

    def _start_invoices(self):
        if hasattr(self,'folder_setup') and not self.folder_setup.matches():
            self.nav.setCurrentRow(Page.FILES);self.folder_setup.schedule();return
        if not self._rules_ready():self.nav.setCurrentRow(Page.RULES);return
        if self.thread or self.invoice_review.process:return
        self._pending_local_start=True
        self._scan()
        if self.thread is None:self._pending_local_start=False

    def _launch_local_batch(self):
        from .navigation import Page
        self.nav.setCurrentRow(Page.INVOICES);self.invoice_review.run(batch=True)

    def _open_recent_invoice(self,*_):
        row=self.recent_invoices.currentRow();records=getattr(self,'_recent_invoice_rows',[])
        if not 0<=row<len(records):return
        from .navigation import Page
        self.nav.setCurrentRow(Page.INVOICES)
        record=records[row]
        if record.get('excel'):
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices
            QDesktopServices.openUrl(QUrl.fromLocalFile(record['excel']['output']));return
        if record.get('status') in ('needs_attention','failed') and record.get('error'):
            self.invoice_review.pdf_path.setText(record['source']);self.invoice_review.show_status(record['error']);return
        if record.get('result') and Path(record['result']).is_file():self.invoice_review.load_result(Path(record['result']))
        else:self.invoice_review.pdf_path.setText(record['source']);self.invoice_review.show_status('尚未读取该发票；点击读取发票继续。')

    def _erp_page(self):
        """递归找出 ERP 录入页（它嵌在页面容器里，没有直接属性引用）。"""
        try:
            for page in self.page_widgets:
                for child in page.findChildren(QWidget):
                    if hasattr(child, "reidentify") and hasattr(child, "reload"):
                        return child
        except Exception:
            pass
        return None

    # ---- 快捷键转发：Ctrl+I / Ctrl+O / Ctrl+Return ----
    # 原来这三处 connect 的是 self._start_ai_recognition 等**不存在的方法**，
    # 构造期 AttributeError 被外层 except 吞掉，结果 Ctrl+I / Ctrl+O / Ctrl+Return
    # 全部静默失效（顶栏按钮被挤掉时就没有任何可用通道，2026-11-20 实测）。
    # 现在统一转发到 ERP 录入页的真实入口：reidentify("ai"/"ocr") 与 start()。
    def _start_ai_recognition(self) -> None:
        page = self._erp_page()
        self._ui_log("shortcut Ctrl+I -> ai recognition"
                     if page is not None else "shortcut Ctrl+I ignored: erp page missing")
        if page is not None:
            page.reidentify("ai")

    def _start_ocr_recognition(self) -> None:
        page = self._erp_page()
        self._ui_log("shortcut Ctrl+O -> ocr recognition"
                     if page is not None else "shortcut Ctrl+O ignored: erp page missing")
        if page is not None:
            page.reidentify("ocr")

    def _start_erp_entry(self) -> None:
        page = self._erp_page()
        self._ui_log("shortcut Ctrl+Return -> erp entry"
                     if page is not None else "shortcut Ctrl+Return ignored: erp page missing")
        if page is not None:
            page.start()

    def _toggle_pause_entry(self) -> None:
        page = self._erp_page()
        if page is None:
            self._ui_log("shortcut Ctrl+P ignored: erp page missing")
            return
        self._ui_log("shortcut Ctrl+P -> pause/resume entry")
        page.toggle_pause()

    def _stop_entry(self) -> None:
        page = self._erp_page()
        if page is None:
            self._ui_log("shortcut Ctrl+T ignored: erp page missing")
            return
        self._ui_log("shortcut Ctrl+T -> stop entry")
        page.stop()

    def _refresh_app(self) -> None:
        """刷新应用：只重载数据与状态，不动进程。改配置后用这个，比重启快。"""
        self._ui_log("refresh_app clicked")
        try:
            page = self._erp_page()
            if page is not None:
                page.reload()
            self.refresh()
            self._refresh_header()
            if getattr(self, "toast", None) is not None:
                self.toast.notify("已刷新：数据与账套状态重新读取")
        except Exception as exc:
            if getattr(self, "toast", None) is not None:
                self.toast.notify(f"刷新失败：{exc}", "error")

    def _ui_log(self, message: str) -> None:
        """把界面动作写进日志文件，便于排查"点了没反应"到底是没点到还是执行失败。"""
        try:
            from ..paths import append_text, DATA_DIR
            append_text(DATA_DIR / "logs" / "ui-events.log",
                        f"{__import__('datetime').datetime.now():%H:%M:%S} {message}\n")
        except Exception:
            pass

    def _restart_app(self) -> None:
        """重启应用：起一个新实例接管，然后本实例退出。

        为什么新实例要带 --wait-lock：新旧共用 data/quickdice.sqlite3.lock，
        直接拉起会拿到"已有实例"返回 2 并弹框退出。新实例先等锁，本实例
        quit() 释放后它立刻接上，用户看到的是"窗口闪一下就回来了"。
        """
        from pathlib import Path
        from PySide6.QtCore import QProcess

        # window.py 位于 src/quickdice/ui/，parents[2] 是 src，parents[3] 才是项目根。
        # 之前写 parents[2] 导致找不到 launch_gui.pyw，点重启只弹"找不到启动脚本"
        # （2026-11-20 用户截图反馈的 toast）。
        root = Path(__file__).resolve().parents[3]
        script = root / "scripts" / "launch_gui.pyw"
        # 用当前正在运行的 Python 重启：.venv 和套件自带的 runtime\python 都适用，不写死 .venv
        import sys
        exe = Path(sys.executable).with_name("pythonw.exe")
        if not script.is_file() or not exe.is_file():
            if getattr(self, "toast", None) is not None:
                self.toast.notify("找不到启动脚本，无法重启", "error")
            return
        args = [str(script), "--data-dir", str(root / "data").replace("\\", "/"), "--wait-lock"]
        self._ui_log(f"restart_app clicked exe={exe.name} script={script.name}")
        # N18（2026-11-22 实测）：录票进行中（含暂停）点重启，后台录票子进程不会跟着退出，
        # 成了没人管的孤儿；新实例一开始录票就删掉暂停开关，旧进程用旧代码和新批次同时操作 ERP。
        # 重启前先结束本实例拉起的录票进程。
        page = getattr(self, "erp_entry", None)
        runner = getattr(page, "runner", None)
        if runner is not None and runner.isRunning():
            self._ui_log("restart_app: 录票进行中，先结束录票进程")
            try:
                page.stop()
                runner.wait(15000)
            except Exception as exc:
                self._ui_log(f"restart_app: 结束录票进程失败 {type(exc).__name__}: {exc}")
        try:
            result = QProcess.startDetached(str(exe), args, str(root))
        except Exception as exc:
            if getattr(self, "toast", None) is not None:
                self.toast.notify(f"重启失败：{exc}", "error")
            return
        # PySide6 返回的是 (started, pid)；以前当 bool 用，tuple 恒真，
        # 启动失败也当成成功，结果旧窗口关了新窗口没起来（2026-11-20 用户反馈）。
        if isinstance(result, tuple):
            started, pid = bool(result[0]), int(result[1] or 0)
        else:
            started, pid = bool(result), 0
        self._ui_log(f"startDetached -> started={started} pid={pid}")
        if not started:
            if getattr(self, "toast", None) is not None:
                self.toast.notify("重启失败：新实例未启动，当前窗口保留", "error")
            return
        # 先别急着退：等 2 秒确认新实例真的活着，再释放锁退出。
        QTimer.singleShot(2000, lambda: self._confirm_restart(pid))

    def _confirm_restart(self, pid: int) -> None:
        """新实例没起来就不退出，把窗口留给用户，而不是关掉后什么都没有。"""
        alive = False
        if pid:
            try:
                import ctypes
                handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
                if handle:
                    code = ctypes.c_ulong()
                    ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
                    alive = code.value == 259          # STILL_ACTIVE
                    ctypes.windll.kernel32.CloseHandle(handle)
            except Exception:
                alive = False
        if not alive:
            self._ui_log("restart: 新实例未存活，保留当前窗口")
            if getattr(self, "toast", None) is not None:
                self.toast.notify("重启失败：新实例没起来，已保留当前窗口", "error")
            return
        app = QApplication.instance()
        # 退出前主动释放实例锁：只 quit 不解锁，新实例 --wait-lock 要白等 30s，
        # 甚至因锁未过期删不掉而直接退出（2026-11-20 用户点重启后应用消失的根因）。
        lock = getattr(app, "_quickdice_lock", None)
        if lock is not None:
            try:
                lock.unlock()
            except Exception:
                pass
        app.quit()

    def _refresh_workspace(self):
        from .dashboard_state import snapshot
        data=snapshot(self)
        # 状态一旦变成"要人管"就提醒一次（同一张票的同一种问题 5 分钟内不重复响，
        # 去重和升级节奏都由 AlertCenter 负责，这里只管把状态喂进去）
        if self.alerts is not None:
            from .alerts import alert_for_status
            for record in data.get("rows") or []:
                info = alert_for_status(str(record.get("status") or ""))
                if not info:
                    continue
                level, hint = info
                name = Path(record.get("source") or "").name or "发票"
                self.alerts.raise_alert(level, name, hint,
                                        key=f"row:{record.get('source')}:{record.get('status')}")
        for key,widget in self.dashboard_counts.items():widget.setText(str(data[key]))
        self.pause_local_button.setEnabled(self.invoice_review.process is not None)
        self.start_local_button.setEnabled(self.invoice_review.process is None)
        self.resume_local_button.setEnabled(self.invoice_review.process is None)
        if hasattr(self,'recent_invoices'):
            names={'pending':'待处理','running':'处理中','review':'待人工核对','done':'已完成本地审核','failed':'处理失败 · 待核对'}
            signature=[(r['source'],r['status'],r.get('result')) for r in data['rows']]
            if signature!=getattr(self,'_recent_signature',None):self.recent_invoices.setRowCount(len(data['rows']))
            self._recent_invoice_rows=data['rows']
            for row,record in enumerate(data['rows']):
                for col,value in enumerate((Path(record['source']).name,names[record['status']])):self.recent_invoices.setItem(row,col,QTableWidgetItem(value))
            self._recent_signature=signature
        batch=data.get('batch');self.batch_overview.setVisible(bool(batch))
        if batch:self.batch_overview.setText(f"本批 {batch['total']} 张 · 已处理 {batch['processed']} · 待核对 {batch['review']} · 失败 {batch['failed']} · 人工确认数未汇总")
        if self.invoice_review.process:
            self.current_task.setText(Path(self.invoice_review.pdf_path.text()).name or '正在读取发票')
            self.progress_bar.setRange(self.invoice_review.progress.minimum(),self.invoice_review.progress.maximum());self.progress_bar.setValue(self.invoice_review.progress.value())
            self.task_progress_label.setText('正在读取，结果待人工核对')
        elif self.thread is None and batch:
            self.current_task.setText(('批次有失败项，等待处理' if batch['failed'] else '批次处理结束，候选等待人工核对') if batch['processed']==batch['total'] else '批次处理中')
            self.progress_bar.setRange(0,max(1,batch['total']));self.progress_bar.setValue(batch['processed']);self.task_progress_label.setText(f"{batch['processed']} / {batch['total']}")
        elif self.thread is None:
            self.current_task.setText('等待人工核对' if data['review'] else '等待开始')
            self.task_progress_label.setText(f"{data['review']} 张待核对")
        if hasattr(self,'business_issues'):
            issues=[]
            if self.invoice_review.document:
                issues.extend((Path(self.invoice_review.document['source_pdf']).name,message,'待人工核对',None) for message in self.invoice_review.problem_rows())
            for task in self.store.tasks(self.company_id) if self.company_id else []:
                if task['status'] in ('PAUSED','ERROR','DUPLICATE','RECOVERING'):
                    issues.append((Path(task['source']).name,ERROR_LABELS.get(task['error_code'],task['error_code'] or '任务中断'),STATUS_LABELS[task['status']],task['id']))
            self._business_issue_rows=issues;self.business_issues.setRowCount(len(issues))
            for row,issue in enumerate(issues):
                for col,value in enumerate(issue[:3]):
                    item=QTableWidgetItem(value);item.setToolTip(value);self.business_issues.setItem(row,col,item)
            self.business_issues.resizeRowsToContents()
        self._refresh_workflow()
        self._refresh_fast_status()

    def _open_business_issue(self,*_):
        row=self.business_issues.currentRow();issues=getattr(self,'_business_issue_rows',[])
        if not 0<=row<len(issues):return
        ident=issues[row][3]
        if ident is None:self.invoice_review.open_section('problems')
        elif ident in getattr(self, "error_task_ids", []):
            # 高级详情页签已移除：直接在隐藏的问题表里定位
            self.issues_table.selectRow(self.error_task_ids.index(ident))

    def _update_folder_tree(self, tasks: list[dict]) -> None:
        if not hasattr(self,"folder_tree"):
            return
        self.folder_tree.clear()
        nodes = {}
        for task in tasks:
            root_key = task["scan_root"]
            if root_key not in nodes:
                node = QTreeWidgetItem([Path(root_key).name or root_key,"",""])
                node.setIcon(0,icon("folder"))
                node.setToolTip(0,root_key)
                self.folder_tree.addTopLevelItem(node)
                nodes[root_key]=node
            parent = nodes[root_key]
            key = root_key
            for segment in Path(task["relative_path"]).parts[:-1]:
                key += "/"+segment
                if key not in nodes:
                    node = QTreeWidgetItem([segment,"",""])
                    node.setIcon(0,icon("folder"))
                    parent.addChild(node)
                    nodes[key]=node
                parent=nodes[key]
            node = QTreeWidgetItem([Path(task["relative_path"]).name,task["cost_center"],STATUS_LABELS[task["status"]]])
            node.setIcon(0,icon("document"))
            node.setToolTip(0,task["source"])
            parent.addChild(node)
        if not tasks:
            self.folder_tree.addTopLevelItem(QTreeWidgetItem(["尚无扫描结果，请先扫描 PDF","",""]))
        self.folder_tree.expandToDepth(2)

    def _refresh_issues(self, tasks: list[dict]) -> None:
        if not hasattr(self,"issues_table"):
            return
        issues = [task for task in tasks if task["status"] in {"ERROR","PAUSED","DUPLICATE","RECOVERING"}]
        signature = (self.company_id,tuple((t["id"],t["status"],t["error_code"],t["retries"]) for t in issues))
        if signature == getattr(self,"_issue_signature",None):
            return
        self._issue_signature=signature
        self.error_task_ids=[task["id"] for task in issues]
        self.issues_table.setRowCount(len(issues))
        self.requeue_button.setEnabled(bool(issues))
        self.issue_summary.set_status(f"{len(issues)} 项异常待核实" if issues else "暂无异常待核实","warning" if issues else "neutral")
        for row,task in enumerate(issues):
            high = task["error_code"] in {ErrorCode.SAVE_UNCLEAR,ErrorCode.DUPLICATE_INVOICE,ErrorCode.UNKNOWN}
            plan = "重复文件需另行核实" if task["status"]=="DUPLICATE" else "人工复核后重排"
            values = [ERROR_LABELS.get(task["error_code"],task["error_code"] or "中断任务"),"高风险" if high else "需处理",Path(task["source"]).name,STATUS_LABELS[task["status"]],plan,str(task["retries"])]
            for col,value in enumerate(values):
                item=QTableWidgetItem(value)
                item.setToolTip(task["relative_path"] if col==2 else value)
                if col==1:
                    item.setForeground(QColor(T.error if high else T.warning))
                self.issues_table.setItem(row,col,item)
        if not issues:
            self.issue_detail.clear()

    def _show_issue(self) -> None:
        row=self.issues_table.currentRow()
        ids=getattr(self,"error_task_ids",[])
        if not 0<=row<len(ids):
            return
        task=self.store.task(ids[row])
        self.requeue_button.setEnabled(task["status"] in {"PAUSED","ERROR"} and self.thread is None)
        messages=[e["message"] for e in self.store.events(self.company_id) if e["task_id"]==task["id"]]
        self.issue_detail.setPlainText(f"发票：{task['relative_path']}\n状态：{STATUS_LABELS[task['status']]}    已重试：{task['retries']}\n异常：{ERROR_LABELS.get(task['error_code'],task['error_code'] or '中断')}\n最近记录：{messages[0] if messages else '暂无记录'}\n恢复只作用于模拟队列，不写入 ERP。")

    def _filter_queue(self, *_args) -> None:
        if not hasattr(self, "queue_search"):
            return
        key = self.queue_search.text().strip().casefold()
        chosen = self.queue_filter.currentData()
        statuses = {t["id"]: t["status"] for t in self.store.tasks(self.company_id)} if self.company_id else {}
        for row, task_id in enumerate(self.task_ids):
            value = " ".join(self.queue.item(row, c).text() for c in (0, 1) if self.queue.item(row, c)).casefold()
            status = statuses.get(task_id, "")
            passes = not chosen or (status in {"PAUSED", "ERROR", "DUPLICATE"} if chosen == "issues" else status == chosen)
            self.queue.setRowHidden(row, key not in value or not passes)
        shown=any(not self.queue.isRowHidden(row) for row in range(self.queue.rowCount()))
        self.queue.empty_label.setText("没有符合筛选条件的发票" if self.queue.rowCount() else self.queue._empty_text)
        self.queue.empty_label.setVisible(not shown)

    def _toggle_task_detail(self) -> None:
        self.task_detail.setVisible(not self.task_detail.isVisible())
        self.detail_button.setText("收起任务详情" if self.task_detail.isVisible() else "查看任务详情")

    def _show_task(self) -> None:
        row = self.queue.currentRow()
        if not 0 <= row < len(self.task_ids):
            self.task_detail.clear()
            return
        task = self.store.task(self.task_ids[row])
        result = json.loads(task["result"])
        if result:
            self.task_detail.setPlainText(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            self.task_detail.setPlainText(f"仅模拟任务\n源文件：{task['source']}\n直接父目录：{task['cost_center']}\n状态：{STATUS_LABELS[task['status']]}\n尚无模拟分析结果。")

    def refresh_logs(self, force: bool = False) -> None:
        events = self.store.events(self.company_id) if self.company_id else []
        selected_level = self.log_filter.currentText()
        if selected_level != "全部级别":
            events = [event for event in events if event["level"] == selected_level]
        key = self.log_search.text().strip().casefold()
        tasks = {task["id"]:task for task in self.store.tasks(self.company_id)} if self.company_id else {}
        if key:
            events = [event for event in events if key in (event["message"]+" "+event["code"]+" "+tasks.get(event["task_id"],{}).get("relative_path","")).casefold()]
        signature = (self.company_id,selected_level,key,tuple(event["id"] for event in events))
        if not force and signature == self._event_signature:
            return
        self._event_signature = signature
        self._shown_events=events
        self.logs_table.setRowCount(len(events))
        company=next((c["name"] for c in self.store.companies() if c["id"]==self.company_id),"")
        for row, event in enumerate(events):
            moment=datetime.fromisoformat(event["created_at"]).astimezone().strftime("%m-%d %H:%M:%S")
            task_name=Path(tasks[event["task_id"]]["source"]).name if event["task_id"] in tasks else "公司操作"
            values = [moment,event["level"],task_name,company,event["code"] or "—",event["message"].splitlines()[-1]]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(event["created_at"] if col==0 else value + ("\n" + event["context"] if col==5 else ""))
                if col==1:
                    item.setForeground(QColor(T.error if event["level"]=="ERROR" else T.warning if event["level"]=="WARNING" else T.secondary))
                self.logs_table.setItem(row, col, item)

    def _toggle_log_detail(self, checked: bool) -> None:
        self.log_detail.setVisible(checked)
        self.log_detail_toggle.setText("收起详细信息" if checked else "展开详细信息")
        if checked:
            self._show_log_detail()

    def _show_log_detail(self) -> None:
        row=self.logs_table.currentRow()
        events=getattr(self,"_shown_events",[])
        if 0<=row<len(events):
            self.log_detail.setPlainText(json.dumps(events[row],ensure_ascii=False,indent=2))

    def resizeEvent(self,event) -> None:
        super().resizeEvent(event)
        if not hasattr(self,"header"):
            return
        compact=self.width()<1120
        self.nav.set_compact(compact)
        self.brand_sub.setVisible(not compact)
        self.company_caption.hide()
        if hasattr(self,"logs_table"):
            widths=[120,65,135,120,125] if compact else [130,75,170,170,160]
            for column,width in enumerate(widths):
                self.logs_table.setColumnWidth(column,width)
        short=self.height()<620
        if hasattr(self,"metric_frames"):
            target = self.page_widgets[min(int(Page.DASHBOARD), len(self.page_widgets) - 1)]
            target.layout().setSpacing(6 if short else 12)
            for frame in self.metric_frames:
                frame.setFixedHeight(50 if short else 56)
            for note in self.metric_notes:
                note.setVisible(not short)
            self.current_frame.layout().setContentsMargins(12,6 if short else 12,12,6 if short else 12)
            self.current_frame.layout().setSpacing(6 if short else 12)
            advanced = getattr(self, "dashboard_advanced", None)
            if advanced is not None:
                show = not short and advanced.isChecked()
                for name in ("result_label", "recent_exception", "detail_button"):
                    widget = getattr(self, name, None)
                    if widget is not None:
                        widget.setVisible(show)
        # 页面属性里存的是控件指针，控件被 Qt 释放后再访问会直接 access violation（A3），
        # 访问前先确认 C++ 对象还活着
        from shiboken6 import isValid
        for page in self.page_widgets:
            if not isValid(page):
                continue
            heading=page.property('heading_control')
            if heading is not None and isValid(heading):heading.setVisible(True)
            subtitle=page.property("subtitle_control")
            if subtitle is not None and isValid(subtitle):
                subtitle.setVisible(not compact)

    def _error(self, message: str) -> None:
        self.statusBar().showMessage(message, 15000)
        if hasattr(self, "toast"):
            self.toast.notify(message, "error")

    def closeEvent(self, event) -> None:
        if hasattr(self,'folder_setup') and not self.folder_setup.stop():event.ignore();return
        if hasattr(self,'model_center') and self.model_center.process is not None:
            self.model_center.stop();event.ignore();return
        if hasattr(self, 'invoice_review') and self.invoice_review.process is not None:
            self.invoice_review.stop()
            event.ignore()
            return
        if hasattr(self, 'invoice_review') and self.invoice_review.has_unsaved:
            self._error('请先保存或放弃发票审核中的人工修正，再关闭窗口。')
            event.ignore()
            return
        if self.thread is not None:
            self._stop()
            event.ignore()
            return
        try:
            if self.company_id:
                self._save_config(silent=True)
                self._persist_stock()
                self._persist_recovery()
        except Exception as exc:
            self._error(f"配置尚未保存：{exc}。请修正后关闭。")
            event.ignore()
            return
        self.timer.stop()
        event.accept()

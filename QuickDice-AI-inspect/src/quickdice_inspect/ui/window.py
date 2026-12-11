"""QuickDice AI Inspect — PySide6 桌面工作台主窗口。

界面风格与 QuickDice-AI-Project 保持统一浅色风格，方便后续两项目合二为一。
所有路径均由用户自由选择或填入，不固定盘符。
"""
from __future__ import annotations


from datetime import datetime
import os
from pathlib import Path
import threading
import time

from PySide6.QtCore import QProcess, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..bridge import QuickDiceBridge
from ..cli import _apply_ai_recognition
from ..config import InspectConfig, load_config, save_config
from ..erp_inspector import ErpInspector
from ..expected import build_expected_for_pdf, load_cost_centers, scan_invoice_pdfs
from ..ledger import InspectLedger
from ..models import InspectMode, InspectResult, InvoiceExpected
from ..network_guard import diagnose_network, ensure_radmin_lan_started, relaunch_quickdice_erp_and_login
from ..paths import DEFAULT_CONFIG_DIR, PROJECT_ROOT, append_text, atomic_write_text
from ..report_docx import generate_docx_report, generate_mode1_summary_docx
from ..store import load_expected_list, load_results_map, save_expected_list, save_results_map

APP_STYLESHEET = """
QMainWindow { background-color: #F5F7FA; }
QFrame#Card {
    background-color: #FFFFFF;
    border: 1px solid #DDE3EC;
    border-radius: 8px;
}
QLabel#Title { font-size: 18px; font-weight: 700; color: #1A365D; }
QLabel#SubTitle { font-size: 12px; color: #5A6B82; }
QLabel#Section { font-size: 13px; font-weight: 600; color: #1A365D; }
QLineEdit, QComboBox {
    background-color: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-radius: 5px;
    padding: 5px 8px;
    min-height: 24px;
}
QLineEdit:focus, QComboBox:focus { border-color: #2563EB; }
QPushButton {
    background-color: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-radius: 6px;
    padding: 6px 14px;
    color: #1E293B;
    font-weight: 500;
}
QPushButton:hover { background-color: #EFF6FF; border-color: #93C5FD; }
QPushButton#Primary {
    background-color: #2563EB;
    border-color: #2563EB;
    color: #FFFFFF;
    font-weight: 600;
}
QPushButton#Primary:hover { background-color: #1D4ED8; }
QPushButton#Danger {
    background-color: #DC2626;
    border-color: #DC2626;
    color: #FFFFFF;
}
QPushButton#Danger:hover { background-color: #B91C1C; }
QPushButton:disabled { background-color: #E2E8F0; color: #94A3B8; border-color: #CBD5E1; }
QTableWidget {
    background-color: #FFFFFF;
    border: 1px solid #DDE3EC;
    border-radius: 6px;
    gridline-color: #EDF2F7;
}
QHeaderView::section {
    background-color: #F1F5F9;
    color: #334155;
    font-weight: 600;
    padding: 6px;
    border: none;
    border-bottom: 1px solid #CBD5E1;
}
QPlainTextEdit {
    background-color: #0F172A;
    color: #E2E8F0;
    border-radius: 6px;
    font-family: Consolas, "Microsoft YaHei", monospace;
    font-size: 12px;
    padding: 6px;
}
QSplitter::handle {
    background-color: #CBD5E1;
    width: 5px;
}
QSplitter::handle:hover { background-color: #2563EB; }
"""


class DropPathEdit(QLineEdit):
    """支持直接从桌面或资源管理器拖入文件夹/文件的路径输入框。"""

    path_dropped = Signal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        urls = event.mimeData().urls()
        if urls:
            local = urls[0].toLocalFile()
            if local:
                p = Path(local)
                chosen = str(p if p.is_dir() else p.parent)
                self.setText(chosen)
                self.path_dropped.emit(chosen)
                event.acceptProposedAction()
                return
        super().dropEvent(event)


class _InputGateMixin:
    """把暂停 / 终止接到共用键鼠层（QuickDice-AI-Project/scripts/keys.py 的输入闸门，2026-12-06）。

    原来暂停只在每张票几个阶段之间查一次、终止要等这张跑完：点了暂停还在动鼠标键盘。
    现在每一次点鼠标、敲键盘之前都过闸：暂停就等，终止就抛一次 StopRequested（之后放行，
    让核对器 Back 退出、不保存）。StopRequested 故意不继承 Exception，不会被中途吞掉。"""

    _stop_event: threading.Event
    _pause_event: threading.Event

    def _install_gate(self, erp_mod) -> None:
        self._stop_acked = False
        keys_mod = getattr(erp_mod, "keys", None)
        self._gate_keys = keys_mod if keys_mod is not None and hasattr(keys_mod, "set_gate") else None
        if self._gate_keys is not None:
            self._stop_cls = self._gate_keys.StopRequested
            self._gate_keys.set_gate(self._input_gate)

    def _remove_gate(self) -> None:
        keys_mod = getattr(self, "_gate_keys", None)
        if keys_mod is not None:
            keys_mod.set_gate(None)

    def _input_gate(self) -> None:
        while self._pause_event.is_set() and not self._stop_event.is_set():
            time.sleep(0.2)
        if self._stop_event.is_set() and not getattr(self, "_stop_acked", False):
            self._stop_acked = True
            raise getattr(self, "_stop_cls", RuntimeError)("用户点了终止")


class InspectWorker(_InputGateMixin, QThread):
    """后台核对/纠错工作线程，避免阻塞桌面界面。"""

    log_signal = Signal(str)
    progress_signal = Signal(int, int)
    item_done_signal = Signal(int, object)  # (row_index, InspectResult)
    finished_signal = Signal(list)

    def __init__(self, cfg: InspectConfig, rows: list[tuple[int, InvoiceExpected]]):
        super().__init__()
        self.cfg = cfg
        self.rows = list(rows)
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        # 实时勾选（2026-12-06 用户要求：点一下勾选立刻生效）：界面线程改、后台线程读，加锁
        self._sel_lock = threading.Lock()
        self._selected = {r for r, _ in self.rows}
        self._latest = {r: e for r, e in self.rows}

    def request_stop(self) -> None:
        self._stop_event.set()
        self._pause_event.clear()

    def update_selection(self, rows: list[tuple[int, InvoiceExpected]]) -> tuple[list[int], list[int]]:
        """界面勾选变化：取消的还没轮到就跳过，新勾选的排到最后。返回 (新加的行, 取消的行)。"""
        with self._sel_lock:
            now = {r for r, _ in rows}
            added = sorted(now - self._selected)
            removed = sorted(self._selected - now)
            queued = {r for r, _ in self.rows}
            for r, e in rows:
                self._latest[r] = e
                if r not in queued:
                    self.rows.append((r, e))
            self._selected = now
        return added, removed

    def set_paused(self, paused: bool) -> None:
        if paused:
            self._pause_event.set()
        else:
            self._pause_event.clear()

    def _wait_if_paused(self) -> None:
        while self._pause_event.is_set() and not self._stop_event.is_set():
            self.msleep(200)

    def run(self) -> None:
        import traceback

        results: list[InspectResult] = []
        try:
            self.log_signal.emit("[启动] 正在加载 ERP 自动化模块...")
            bridge = QuickDiceBridge(self.cfg.resolved_reuse_project())
            erp_mod = bridge.import_module("erp_entry")
            self._install_gate(erp_mod)
            # 仅当选中发票里有「尚未识别」的票时才加载参考表，提速且避免卡顿
            ref_bundle = None
            need_ai = any(not exp.recognized for _r, exp in self.rows)
            if need_ai:
                ref_mod = bridge.import_module("quickdice.references")
                if ref_mod and self.cfg.reference_dir and Path(self.cfg.reference_dir).is_dir():
                    try:
                        self.log_signal.emit("[启动] 正在加载参考表（Suppliers / Cost-Centers）...")
                        ref_bundle = ref_mod.load_references(Path(self.cfg.reference_dir))
                    except Exception as exc:
                        self.log_signal.emit(f"[警告] 加载参考表失败：{exc}")

            # 开工前必须把 Radmin LAN 切到前台（不收起），再把 VAT Purchase Register 切回前台
            self.log_signal.emit("[启动] 正在唤起 Radmin LAN 并切回 VAT Purchase Register...")
            ensure_radmin_lan_started(erp_entry_mod=erp_mod, log_fn=lambda msg: self.log_signal.emit(msg))
            inspector = ErpInspector(
                cfg=self.cfg,
                bridge=bridge,
                log_fn=lambda msg: self.log_signal.emit(msg),
                stop_check=self._stop_event.is_set,
                pause_check=self._wait_if_paused,
            )
            ledger = InspectLedger(self.cfg.resolved_output_dir())
            prev_map = load_results_map(self.cfg.resolved_output_dir())
            total = len(self.rows)

            for idx, (row_idx, expected) in enumerate(self.rows, start=1):
                self._wait_if_paused()
                if self._stop_event.is_set():
                    self.log_signal.emit("[终止] 已收到终止指令，停止后续核对。")
                    break
                total = len(self.rows)
                with self._sel_lock:
                    still = row_idx in self._selected
                    expected = self._latest.get(row_idx, expected)
                if not still:
                    self.log_signal.emit(f"[勾选] ({idx}/{total}) {expected.voucher_no or expected.filename} 已取消勾选，跳过")
                    self.progress_signal.emit(idx, total)
                    continue
                key = expected.voucher_no or expected.filename
                prev_res = prev_map.get(key)
                if prev_res and prev_res.overall_status in ("通过", "已自动纠错"):
                    self.log_signal.emit(f"[记忆跳过] ({idx}/{total}) {key} 已核对通过（{prev_res.overall_status}），无需重复打开")
                    results.append(prev_res)
                    self.progress_signal.emit(idx, total)
                    continue
                if not expected.recognized:
                    self.log_signal.emit(f"[识别] ({idx}/{total}) 正在识别原发票：{expected.voucher_no} ｜ {expected.filename}")
                    try:
                        _apply_ai_recognition(expected, self.cfg, bridge, ref_bundle=ref_bundle)
                        self.log_signal.emit(
                            f"  -> 票号={expected.invoice_no} | 供应商={expected.supplier_code} | 明细={len(expected.lines)}行 | VAT={expected.vat_total} | Total={expected.grand_total}"
                        )
                    except Exception as exc:
                        err_msg = f"原发票 AI 识别失败：{exc}"
                        self.log_signal.emit(f"[错误] {expected.voucher_no} {err_msg}（不跳过核对，标记失败）")
                        res = InspectResult(
                            voucher_no=expected.voucher_no,
                            invoice_no=expected.invoice_no,
                            pdf_path=expected.pdf_path,
                            mode=self.cfg.mode,
                            overall_status="失败",
                            error=err_msg,
                            checked_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        )
                        ledger.record(res)
                        results.append(res)
                        self.item_done_signal.emit(row_idx, res)
                        self.progress_signal.emit(idx, total)
                        continue
                self.log_signal.emit(
                    f"--- ({idx}/{total}) 开始核对：{expected.voucher_no or '无凭证号'} ｜ {expected.filename} ---"
                )
                res = inspector.inspect_one(expected, prev_result=prev_res)
                ledger.record(res)
                results.append(res)
                self.item_done_signal.emit(row_idx, res)
                self.progress_signal.emit(idx, total)
                if self._stop_event.is_set():
                    self.log_signal.emit("[终止] 已在键鼠动作前停下，当前凭证已 Back 退出、未保存。")
                    break
        except Exception as exc:
            self.log_signal.emit(f"[致命错误] 后台线程异常：{type(exc).__name__}: {exc}\n{traceback.format_exc()}")
        except BaseException as exc:                # StopRequested：在打开凭证之前就停下了
            if type(exc).__name__ != "StopRequested":
                raise
            self.log_signal.emit("[终止] 已在键鼠动作前停下（还没打开凭证）。")
        finally:
            self._remove_gate()
            self.finished_signal.emit(results)


def _order_october_folders(oct_dir: Path) -> list[Path]:
    """按用户要求的顺序排列 10 月份子文件夹：1001-1012 → 1013-1019 → ... → 补票3（含补票3，不含之后）。"""
    import re

    excluded = {"corrected", "output", "outputs", "preflight", "_archive", ".git", "__pycache__"}
    dirs = [d for d in oct_dir.iterdir() if d.is_dir() and d.name.lower() not in excluded]

    def _key(p: Path):
        n = p.name.strip()
        m_num = re.match(r"^(\d+)", n)
        if m_num:
            return (0, int(m_num.group(1)), n)
        m_bu = re.search(r"补票\s*(\d*)", n)
        if m_bu:
            idx = int(m_bu.group(1)) if m_bu.group(1) else 0
            return (1, idx, n)
        return (2, 0, n)

    dirs.sort(key=_key)
    ordered: list[Path] = []
    for d in dirs:
        ordered.append(d)
        if "补票3" in d.name or "补票 3" in d.name:
            break
    return ordered


class OvernightWorker(_InputGateMixin, QThread):
    """通宵值守线程：先滚屏全量查 10 月份 600+ 票三金额出桌面 Excel，再按文件夹依次做 13 项模式 2 核对直到补票3。"""

    log_signal = Signal(str)
    finished_signal = Signal(list)

    def __init__(
        self,
        cfg: InspectConfig,
        oct_dir: Path,
        desktop_xlsx: Path,
        skip_phase1: bool = False,
        start_folder: str = "",
        start_voucher: str = "",
    ):
        super().__init__()
        self.cfg = cfg
        self.oct_dir = oct_dir
        self.desktop_xlsx = desktop_xlsx
        self.skip_phase1 = skip_phase1
        self.start_folder = (start_folder or "").strip()
        self.start_voucher = (start_voucher or "").strip().upper()
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()

    def request_stop(self) -> None:
        self._stop_event.set()
        self._pause_event.clear()

    def set_paused(self, paused: bool) -> None:
        if paused:
            self._pause_event.set()
        else:
            self._pause_event.clear()

    def _wait_if_paused(self) -> None:
        while self._pause_event.is_set() and not self._stop_event.is_set():
            self.msleep(200)

    def run(self) -> None:
        import traceback
        from ..register_audit import audit_october_three_amounts, scrape_register_all_rows

        all_results: list[InspectResult] = []
        try:
            self.log_signal.emit("========== 启动通宵全自动任务 ==========")
            bridge = QuickDiceBridge(self.cfg.resolved_reuse_project())
            erp_mod = bridge.import_module("erp_entry")
            self._install_gate(erp_mod)
            out_dir = self.cfg.resolved_output_dir()

            # 阶段 1：滚屏读 Register 全部 ~696 张三金额 + 比对 10 月份全部 600+ PDF → 桌面 Excel
            if not self.skip_phase1 and not self._stop_event.is_set():
                self.log_signal.emit(f"[阶段1/2] 开始 10 月份全量三金额快查：{self.oct_dir}")
                erp_rows = scrape_register_all_rows(
                    erp_entry_mod=erp_mod,
                    output_dir=out_dir,
                    log_fn=lambda msg: self.log_signal.emit(msg),
                    stop_check=self._stop_event.is_set,
                )
                if not self._stop_event.is_set():
                    audit_october_three_amounts(
                        oct_dir=self.oct_dir,
                        erp_rows=erp_rows,
                        cfg=self.cfg,
                        bridge=bridge,
                        desktop_xlsx=self.desktop_xlsx,
                        log_fn=lambda msg: self.log_signal.emit(msg),
                        stop_check=self._stop_event.is_set,
                    )
                self.log_signal.emit(f"[阶段1/2 完成] 桌面 Excel 已输出：{self.desktop_xlsx}")

            if self._stop_event.is_set():
                return

            # 阶段 2：按文件夹依次跑完整 13 项模式 2 核对与纠错（1001-1012 → 1013-1019 → ... → 补票3）
            folders = _order_october_folders(self.oct_dir)
            if self.start_folder:
                for i, f in enumerate(folders):
                    if self.start_folder in f.name:
                        folders = folders[i:]
                        self.log_signal.emit(f"[断点续跑] 从指定目录「{f.name}」开始，跳过前面已完成目录")
                        break
            self.log_signal.emit(
                f"[阶段2/2] 共排定 {len(folders)} 个子文件夹依次核对：{' → '.join(f.name for f in folders)}"
            )
            ref_bundle = None
            ref_mod = bridge.import_module("quickdice.references")
            if ref_mod and self.cfg.reference_dir and Path(self.cfg.reference_dir).is_dir():
                try:
                    ref_bundle = ref_mod.load_references(Path(self.cfg.reference_dir))
                except Exception as exc:
                    self.log_signal.emit(f"[警告] 加载参考表失败：{exc}")

            ensure_radmin_lan_started(erp_entry_mod=erp_mod, log_fn=lambda msg: self.log_signal.emit(msg))
            inspector = ErpInspector(
                cfg=self.cfg,
                bridge=bridge,
                log_fn=lambda msg: self.log_signal.emit(msg),
                stop_check=self._stop_event.is_set,
                pause_check=self._wait_if_paused,
            )
            ledger = InspectLedger(out_dir)
            cc_list = load_cost_centers(self.cfg.reference_dir)
            entry_cache = bridge.load_entry_data()

            for f_idx, folder in enumerate(folders, start=1):
                if self._stop_event.is_set():
                    break
                pdfs = scan_invoice_pdfs(folder)
                self.log_signal.emit(f"\n===== [目录 {f_idx}/{len(folders)}] 开始核对文件夹：{folder.name}（共 {len(pdfs)} 张） =====")
                prev_map = load_results_map(out_dir)
                folder_results: list[InspectResult] = []
                consec_no_erp = 0

                for idx, pdf_path in enumerate(pdfs, start=1):
                    self._wait_if_paused()
                    if self._stop_event.is_set():
                        break
                    expected = build_expected_for_pdf(pdf_path, self.cfg, bridge, entry_cache=entry_cache, cost_centers=cc_list)
                    key = expected.voucher_no or expected.filename
                    if f_idx == 1 and self.start_voucher:
                        if self.start_voucher in (key or "").upper():
                            self.log_signal.emit(f"[断点续跑] 命中起始凭证 {self.start_voucher}，从此张继续核对")
                            self.start_voucher = ""
                        else:
                            prev_res = prev_map.get(key)
                            if prev_res:
                                folder_results.append(prev_res)
                                all_results.append(prev_res)
                            continue
                    prev_res = prev_map.get(key)
                    if prev_res and prev_res.overall_status in ("通过", "已自动纠错"):
                        self.log_signal.emit(f"[记忆跳过] ({idx}/{len(pdfs)}) {key} 已通过/已纠错，跳过")
                        folder_results.append(prev_res)
                        all_results.append(prev_res)
                        continue
                    if not expected.recognized:
                        self.log_signal.emit(f"[识别] ({idx}/{len(pdfs)}) {expected.voucher_no} ｜ {expected.filename}")
                        try:
                            _apply_ai_recognition(expected, self.cfg, bridge, ref_bundle=ref_bundle)
                            self.log_signal.emit(
                                f"  -> 票号={expected.invoice_no} | 供应商={expected.supplier_code} | 明细={len(expected.lines)}行 | VAT={expected.vat_total} | Total={expected.grand_total}"
                            )
                        except Exception as exc:
                            err_msg = f"原发票 AI 识别失败：{exc}"
                            self.log_signal.emit(f"[错误] {expected.voucher_no} {err_msg}")
                            res = InspectResult(
                                voucher_no=expected.voucher_no,
                                invoice_no=expected.invoice_no,
                                pdf_path=expected.pdf_path,
                                mode=self.cfg.mode,
                                overall_status="失败",
                                error=err_msg,
                                checked_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                            )
                            ledger.record(res)
                            prev_map[key] = res
                            save_results_map(prev_map, out_dir)
                            folder_results.append(res)
                            all_results.append(res)
                            continue

                    self.log_signal.emit(f"--- [{folder.name}] ({idx}/{len(pdfs)}) 开始核对：{expected.voucher_no} ｜ {expected.filename} ---")
                    try:
                        res = inspector.inspect_one(expected, prev_result=prev_res)
                    except Exception as exc:
                        self.log_signal.emit(f"[单票异常] {expected.voucher_no} 捕获未预期异常，记录失败并继续下一张：{type(exc).__name__}: {exc}")
                        res = InspectResult(
                            voucher_no=expected.voucher_no,
                            invoice_no=expected.invoice_no,
                            pdf_path=expected.pdf_path,
                            mode=self.cfg.mode,
                            overall_status="失败",
                            error=f"{type(exc).__name__}: {exc}",
                            checked_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        )
                    ledger.record(res)
                    prev_map[key] = res
                    save_results_map(prev_map, out_dir)
                    folder_results.append(res)
                    all_results.append(res)
                    if res.overall_status == "失败" and "未找到 QuickDice 的 VAT Purchase Register" in (res.error or ""):
                        consec_no_erp += 1
                        if consec_no_erp >= 3:
                            self.log_signal.emit("[熔断停止] 连续 3 张未检测到 VAT Purchase Register 窗口（ERP 可能已关闭/闪退），已自动停止等待人工重新打开 ERP！")
                            self._stop_event.set()
                            break
                    else:
                        consec_no_erp = 0

                if folder_results:
                    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
                    safe_name = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in folder.name)[:30]
                    docx_path = out_dir / f"QuickDice-核对报告-{safe_name}-{ts}.docx"
                    try:
                        generate_docx_report(folder_results, docx_path, mode_label="模式 2：核对并自动纠错")
                        self.log_signal.emit(f"[目录报告] {folder.name} 已生成 DOCX：{docx_path}")
                    except Exception as exc:
                        self.log_signal.emit(f"[警告] {folder.name} 生成 DOCX 失败：{exc}")

            self.log_signal.emit("========== 通宵全自动任务全部结束 ==========")
        except Exception as exc:
            self.log_signal.emit(f"[致命错误] 通宵任务异常：{type(exc).__name__}: {exc}\n{traceback.format_exc()}")
        except BaseException as exc:                # StopRequested：在打开凭证之前就停下了
            if type(exc).__name__ != "StopRequested":
                raise
            self.log_signal.emit("[终止] 已在键鼠动作前停下。")
        finally:
            self._remove_gate()
            self.finished_signal.emit(all_results)


class RelaunchErpWorker(QThread):
    """后台安全重拉 QuickDice ERP 并自动登录的 QThread（通过 Signal 写日志，绝不跨线程碰 Qt 控件）。"""

    log_signal = Signal(str)
    done_signal = Signal(bool, dict)

    def __init__(self, cfg: InspectConfig, then_payload: dict):
        super().__init__()
        self.cfg = cfg
        self.then_payload = then_payload

    def run(self) -> None:
        ok = False
        try:
            bridge = QuickDiceBridge(self.cfg.resolved_reuse_project())
            erp_mod = bridge.import_module("erp_entry")
            ok = relaunch_quickdice_erp_and_login(
                erp_mod,
                bridge,
                output_dir=self.cfg.resolved_output_dir(),
                log_fn=lambda msg: self.log_signal.emit(msg),
                erp_user_id=self.cfg.erp_user_id,
                erp_password=self.cfg.erp_password,
            )
        except Exception as exc:
            self.log_signal.emit(f"[重拉ERP] 异常：{exc}")
        self.done_signal.emit(ok, self.then_payload)


class InvoiceDetailDrawer(QFrame):
    """右侧滑出式单票 13 项核对明细抽屉（双击左侧发票行打开，点关闭收起）。"""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("Card")
        self.setStyleSheet(
            "QFrame#Card { background-color: #FFFFFF; border-left: 2px solid #2563EB; border-radius: 0px; }"
        )
        self._pdf_path = ""

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        head = QHBoxLayout()
        self.lbl_title = QLabel("单票 13 项核对明细")
        self.lbl_title.setObjectName("Section")
        self.lbl_title.setWordWrap(True)
        head.addWidget(self.lbl_title, 1)

        self.btn_open_pdf = QPushButton("打开原 PDF")
        self.btn_open_pdf.clicked.connect(self._on_open_pdf)
        head.addWidget(self.btn_open_pdf)

        btn_close = QPushButton("× 关闭")
        btn_close.clicked.connect(self.hide)
        head.addWidget(btn_close)
        layout.addLayout(head)

        self.lbl_meta = QLabel("")
        self.lbl_meta.setObjectName("SubTitle")
        self.lbl_meta.setWordWrap(True)
        layout.addWidget(self.lbl_meta)

        self.tbl = QTableWidget(0, 5)
        self.tbl.setHorizontalHeaderLabels(["核对项", "原发票标准值", "ERP 实际值", "状态", "说明"])
        self.tbl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.tbl.horizontalHeader().setStretchLastSection(True)
        self.tbl.setColumnWidth(0, 150)
        self.tbl.setColumnWidth(1, 130)
        self.tbl.setColumnWidth(2, 130)
        self.tbl.setColumnWidth(3, 80)
        self.tbl.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        layout.addWidget(self.tbl, 1)
        self.hide()

    def show_invoice(self, exp: InvoiceExpected | None, res: InspectResult | None) -> None:
        self.tbl.setRowCount(0)
        self._pdf_path = (res.pdf_path if res else (exp.pdf_path if exp else "")) or ""
        self.btn_open_pdf.setEnabled(bool(self._pdf_path and Path(self._pdf_path).is_file()))

        if res is None:
            if exp is None:
                return
            self.lbl_title.setText(f"单票核对明细：{exp.voucher_no or '未解析凭证号'} ｜ {exp.invoice_no or '-'}")
            self.lbl_meta.setText(
                f"原文件：{exp.filename}    方向：{exp.reading_direction.upper()}"
                + (f"（转正 {exp.rotation_applied}°）" if exp.rotation_applied else "")
                + "    状态：尚未执行 ERP 核对"
            )
        else:
            self.lbl_title.setText(f"单票核对明细：{res.voucher_no} ｜ {res.invoice_no} ｜ {res.overall_status}")
            meta = f"原文件：{Path(res.pdf_path).name}"
            if res.actions_taken:
                meta += f"    已执行：{'；'.join(res.actions_taken)}"
            if res.error:
                meta += f"    异常：{res.error}"
            self.lbl_meta.setText(meta)
            for c in res.checks:
                r = self.tbl.rowCount()
                self.tbl.insertRow(r)
                self.tbl.setItem(r, 0, QTableWidgetItem(c.label))
                self.tbl.setItem(r, 1, QTableWidgetItem(c.expected or "-"))
                self.tbl.setItem(r, 2, QTableWidgetItem(c.actual or "-"))
                self.tbl.setItem(r, 3, QTableWidgetItem(c.status.value))
                self.tbl.setItem(r, 4, QTableWidgetItem(c.detail or c.fixed_value or "-"))

        self.sync_geometry()
        self.show()
        self.raise_()

    def sync_geometry(self) -> None:
        p = self.parentWidget()
        if p is None:
            return
        w = max(560, int(p.width() * 0.56))
        w = min(w, p.width() - 40)
        self.setGeometry(p.width() - w, 0, w, p.height())

    def _on_open_pdf(self) -> None:
        if self._pdf_path and Path(self._pdf_path).is_file():
            try:
                os.startfile(self._pdf_path)
            except Exception:
                pass


class InspectMainWindow(QMainWindow):
    """QuickDice AI Inspect 桌面主窗口。"""

    def __init__(self, config_dir: Path | None = None):
        super().__init__()
        self._config_dir = config_dir
        self.cfg = load_config(config_dir)
        self._items: list[InvoiceExpected] = []
        self._results: dict[int, InspectResult] = {}
        self._worker: InspectWorker | None = None
        self._paused = False

        self.setWindowTitle("QuickDice AI Inspect — 发票核对与自动纠错助手")
        self.setMinimumSize(780, 520)
        self.setAcceptDrops(True)
        self.setStyleSheet(APP_STYLESHEET)

        self._build_ui()
        self._load_cfg_to_ui()
        self._check_reuse_status()
        self._fit_to_screen()
        self._load_persisted_data()
        self._init_command_watcher()

    def _init_command_watcher(self) -> None:
        """每秒轮询 data/gui-command.json，支持外部下发控制指令（扫描/核对/暂停/终止/重启）。"""
        self._cmd_file = (self._config_dir or DEFAULT_CONFIG_DIR) / "gui-command.json"
        self._cmd_timer = QTimer(self)
        self._cmd_timer.setInterval(1000)
        self._cmd_timer.timeout.connect(self._poll_command)
        self._cmd_timer.start()

    def _poll_command(self) -> None:
        import json

        if not self._cmd_file.is_file():
            return
        try:
            raw = self._cmd_file.read_text(encoding="utf-8")
            self._cmd_file.unlink(missing_ok=True)
            data = json.loads(raw)
        except Exception:
            return
        if not isinstance(data, dict):
            return
        cmd = str(data.get("cmd") or "").strip().lower()
        if not cmd:
            return
        self._log(f"[指令] 收到桌面控制指令：{cmd}")
        if cmd == "scan":
            self._on_scan()
        elif cmd == "reload":
            self._load_persisted_data()
        elif cmd == "start":
            if data.get("mode"):
                idx = self.cmb_mode.findData(str(data["mode"]))
                if idx >= 0:
                    self.cmb_mode.setCurrentIndex(idx)
            if "fix_only" in data and isinstance(data["fix_only"], list):
                self.cfg.fix_only = [str(x).strip() for x in data["fix_only"] if str(x).strip()]
                self._log(f"[限定修正] 只修：{self.cfg.fix_only}" if self.cfg.fix_only else "[限定修正] 未限定字段（按模式默认执行）")
            vouchers = data.get("vouchers")
            if isinstance(vouchers, list) and vouchers:
                wanted = {str(v).strip().upper() for v in vouchers if str(v).strip()}
                for r in range(self.tbl_invoices.rowCount()):
                    exp = self._items[r]
                    vno = (exp.voucher_no or "").upper()
                    fname = exp.filename.upper()
                    hit = any(w in vno or w in fname for w in wanted)
                    item = self.tbl_invoices.item(r, 0)
                    if item:
                        item.setCheckState(Qt.CheckState.Checked if hit else Qt.CheckState.Unchecked)
            else:
                voucher = str(data.get("voucher") or "").strip().upper()
                if voucher:
                    for r in range(self.tbl_invoices.rowCount()):
                        exp = self._items[r]
                        hit = voucher in (exp.voucher_no or "").upper() or voucher in exp.filename.upper()
                        item = self.tbl_invoices.item(r, 0)
                        if item:
                            item.setCheckState(Qt.CheckState.Checked if hit else Qt.CheckState.Unchecked)
            self._on_start()
        elif cmd == "pause":
            if self._worker and not self._paused:
                self._on_pause_toggle()
        elif cmd == "resume":
            if self._worker and self._paused:
                self._on_pause_toggle()
        elif cmd == "stop":
            self._on_stop()
        elif cmd == "overnight_mission":
            oct_dir = Path(str(data.get("oct_dir") or ""))
            desktop_xlsx = Path(str(data.get("desktop_xlsx") or (Path.home() / "Desktop" / "10月份发票三金额核对差异表.xlsx")))
            skip_p1 = bool(data.get("skip_phase1", False))
            start_folder = str(data.get("start_folder") or "").strip()
            start_voucher = str(data.get("start_voucher") or "").strip()
            if not oct_dir.is_dir():
                self._log(f"[错误] 通宵任务目录不存在：{oct_dir}")
                return
            if problem := QuickDiceBridge(self.cfg.resolved_reuse_project()).screen_problem():
                self._log(f"[错误] 屏幕设置不对，不能开始：{problem}")
                return
            self._save_ui_to_cfg(silent=True)
            self.cfg.mode = InspectMode.AUDIT_AND_FIX
            self._set_running(True)
            self._worker = OvernightWorker(
                self.cfg,
                oct_dir,
                desktop_xlsx,
                skip_phase1=skip_p1,
                start_folder=start_folder,
                start_voucher=start_voucher,
            )
            self._worker.log_signal.connect(self._log)
            self._worker.finished_signal.connect(self._on_finished)
            self._worker.start()
        elif cmd == "relaunch_erp":
            self._save_ui_to_cfg(silent=True)
            self._log("[重拉ERP] 收到重拉 QuickDice ERP 并自动登录指令...")
            then_oct = str(data.get("oct_dir") or "").strip()
            then_payload = {}
            if then_oct:
                then_payload = {
                    "cmd": "overnight_mission",
                    "oct_dir": then_oct,
                    "desktop_xlsx": str(data.get("desktop_xlsx") or (Path.home() / "Desktop" / "10月份发票三金额核对差异表.xlsx")),
                    "skip_phase1": True,
                    "start_folder": str(data.get("start_folder") or "").strip(),
                    "start_voucher": str(data.get("start_voucher") or "").strip(),
                }

            def _on_relaunch_done(ok: bool, payload: dict) -> None:
                self._log(f"[重拉ERP] 完成，结果={'成功进入10月份列表' if ok else '未成功，请检查日志/截屏'}")
                if ok and payload:
                    import json as _json
                    atomic_write_text(self._cmd_file, _json.dumps(payload, ensure_ascii=False))

            self._relaunch_worker = RelaunchErpWorker(self.cfg, then_payload)
            self._relaunch_worker.log_signal.connect(self._log)
            self._relaunch_worker.done_signal.connect(_on_relaunch_done)
            self._relaunch_worker.start()
        elif cmd == "restart":
            self._log("[重启] 正在拉起新版桌面端并退出当前实例...")
            launch_cmd = PROJECT_ROOT / "launch.cmd"
            if launch_cmd.is_file():
                QProcess.startDetached("cmd.exe", ["/c", str(launch_cmd)], str(PROJECT_ROOT))
            self.close()

    def _load_persisted_data(self) -> None:
        """启动时自动加载命令行或上次跑通的清单与核对结果。"""
        out_dir = self.cfg.resolved_output_dir()
        items = load_expected_list(out_dir)
        res_map = load_results_map(out_dir)
        if not items:
            return
        self._items = items
        self._results.clear()
        self.tbl_invoices.setRowCount(0)
        for idx, exp in enumerate(items):
            self._append_invoice_row(exp)
            key = exp.voucher_no or exp.filename
            if key in res_map:
                self._on_item_done(idx, res_map[key])
                # 已核对通过的票默认取消勾选，下次跑批只跑未完成的票
                if res_map[key].overall_status in ("通过", "已自动纠错"):
                    chk = self.tbl_invoices.item(idx, 0)
                    if chk:
                        chk.setCheckState(Qt.CheckState.Unchecked)
        recognized_n = sum(1 for x in self._items if x.recognized)
        vno_n = sum(1 for x in self._items if x.voucher_no)
        done_n = len(self._results)
        self.lbl_summary.setText(
            f"共 {len(self._items)} 张 ｜ 有凭证号 {vno_n} 张 ｜ 已识别 {recognized_n} 张 ｜ 已核对 {done_n} 张"
        )
        self._log(f"[同步] 已自动载入共享数据：{len(self._items)} 张发票（已识别 {recognized_n} 张，已核对 {done_n} 张）。")

    def _fit_to_screen(self) -> None:
        """确保窗口完全落在主屏可用区域内，标题栏绝不跑出屏幕外。"""
        screen = QApplication.primaryScreen()
        if screen is None:
            self.resize(1100, 680)
            self.move(60, 40)
            return
        avail = screen.availableGeometry()
        w = min(1120, max(820, avail.width() - 80))
        h = min(680, max(540, avail.height() - 80))
        self.resize(w, h)
        x = avail.x() + max(20, (avail.width() - w) // 2)
        y = avail.y() + max(20, (avail.height() - h) // 2)
        self.move(x, y)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        urls = event.mimeData().urls()
        if urls:
            local = urls[0].toLocalFile()
            if local:
                p = Path(local)
                folder = str(p if p.is_dir() else p.parent)
                self.ed_invoices.setText(folder)
                self._save_ui_to_cfg(silent=True)
                self._log(f"[拖入目录] 已将原发票目录设为：{folder}")
                event.acceptProposedAction()
                return
        super().dropEvent(event)

    def _build_ui(self) -> None:
        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        # 顶栏
        header = QHBoxLayout()
        title_box = QVBoxLayout()
        lbl_title = QLabel("QuickDice ERP 发票核对与自动纠错工作台")
        lbl_title.setObjectName("Title")
        self.lbl_reuse = QLabel("正在检测复用项目...")
        self.lbl_reuse.setObjectName("SubTitle")
        title_box.addWidget(lbl_title)
        title_box.addWidget(self.lbl_reuse)
        header.addLayout(title_box, 1)

        self.btn_net_check = QPushButton("检查网络与 Radmin LAN")
        self.btn_net_check.clicked.connect(self._on_check_network)
        header.addWidget(self.btn_net_check)
        root.addLayout(header)

        # 配置卡片
        cfg_card = QFrame()
        cfg_card.setObjectName("Card")
        grid = QGridLayout(cfg_card)
        grid.setContentsMargins(12, 10, 12, 10)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)

        self.ed_invoices = DropPathEdit()
        self.ed_invoices.setPlaceholderText("可直接拖入文件夹，或点浏览选择原发票目录（任意盘符）")
        self.ed_invoices.path_dropped.connect(lambda _: self._save_ui_to_cfg(silent=True))
        btn_inv = QPushButton("浏览...")
        btn_inv.clicked.connect(lambda: self._pick_dir(self.ed_invoices, "选择原发票目录"))

        self.ed_ref = DropPathEdit()
        self.ed_ref.setPlaceholderText("可拖入参考资料目录（含 Suppliers / Purchase-Accounts / 可选 Cost-Centers）")
        self.ed_ref.path_dropped.connect(lambda _: self._save_ui_to_cfg(silent=True))
        btn_ref = QPushButton("浏览...")
        btn_ref.clicked.connect(lambda: self._pick_dir(self.ed_ref, "选择参考资料目录"))

        self.ed_output = DropPathEdit()
        self.ed_output.setPlaceholderText("可拖入报告输出目录（DOCX 报告与台账，任意盘符）")
        self.ed_output.path_dropped.connect(lambda _: self._save_ui_to_cfg(silent=True))
        btn_out = QPushButton("浏览...")
        btn_out.clicked.connect(lambda: self._pick_dir(self.ed_output, "选择报告输出目录"))

        self.ed_reuse = DropPathEdit()
        self.ed_reuse.setPlaceholderText("留空自动查找录票程序")
        self.ed_reuse.path_dropped.connect(lambda _: self._save_ui_to_cfg(silent=True))
        btn_reuse = QPushButton("浏览...")
        btn_reuse.clicked.connect(lambda: self._pick_dir(self.ed_reuse, "选择复用的 QuickDice-AI-Project 目录"))

        grid.addWidget(QLabel("原发票目录："), 0, 0)
        grid.addWidget(self.ed_invoices, 0, 1)
        grid.addWidget(btn_inv, 0, 2)
        grid.addWidget(QLabel("报告输出目录："), 0, 3)
        grid.addWidget(self.ed_output, 0, 4)
        grid.addWidget(btn_out, 0, 5)

        grid.addWidget(QLabel("参考资料目录："), 1, 0)
        grid.addWidget(self.ed_ref, 1, 1)
        grid.addWidget(btn_ref, 1, 2)
        grid.addWidget(QLabel("复用主项目："), 1, 3)
        grid.addWidget(self.ed_reuse, 1, 4)
        grid.addWidget(btn_reuse, 1, 5)

        # 参数行（拆成两行，防止撑宽窗口超出屏幕）
        opts1 = QHBoxLayout()
        opts1.setSpacing(10)

        opts1.addWidget(QLabel("凭证前缀："))
        self.ed_prefix = QLineEdit()
        self.ed_prefix.setFixedWidth(100)
        self.ed_prefix.setPlaceholderText("如 PUR-年份-")
        opts1.addWidget(self.ed_prefix)

        opts1.addWidget(QLabel("申报月份："))
        from .month_picker import YearMonthPicker
        self.ed_month = YearMonthPicker()   # 年份 + 12 个月下拉，读写仍是 YYYY-MM
        opts1.addWidget(self.ed_month)

        opts1.addWidget(QLabel("运行模式："))
        self.cmb_mode = QComboBox()
        self.cmb_mode.addItem("模式 1：仅核对出简报文档（只看不改）", InspectMode.AUDIT_ONLY.value)
        self.cmb_mode.addItem("模式 2：核对并自动纠错（改完保存）", InspectMode.AUDIT_AND_FIX.value)
        self.cmb_mode.setMinimumWidth(230)
        opts1.addWidget(self.cmb_mode)
        opts1.addStretch(1)
        grid.addLayout(opts1, 2, 0, 1, 6)

        # UserID / Password 放第二行：申报月份改成「年 + 月」两个下拉后第一行放不下，
        # 「UserID」标签被运行模式下拉框压住（用户 2026-12-05 截图）
        opts2 = QHBoxLayout()
        opts2.setSpacing(14)
        self.chk_cc = QCheckBox("核对成本中心（无表/不像自动跳过）")
        self.chk_cc.setChecked(True)
        opts2.addWidget(self.chk_cc)

        self.chk_lines = QCheckBox("明细有错自动重传（最多3次）")
        self.chk_lines.setChecked(True)
        opts2.addWidget(self.chk_lines)

        opts2.addWidget(QLabel("UserID："))
        self.ed_erp_user_id = QLineEdit()
        self.ed_erp_user_id.setFixedWidth(105)
        self.ed_erp_user_id.setPlaceholderText("可选：掉线重登")
        self.ed_erp_user_id.setToolTip("可选：填写 QuickDice ERP 登录 User ID，夜间掉线退回登录框时 AI 巡护可自动登录继续")
        opts2.addWidget(self.ed_erp_user_id)

        opts2.addWidget(QLabel("Password："))
        self.ed_erp_password = QLineEdit()
        self.ed_erp_password.setFixedWidth(105)
        self.ed_erp_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.ed_erp_password.setPlaceholderText("可选密码")
        self.ed_erp_password.setToolTip("可选：填写 QuickDice ERP 登录密码（留空则掉线时不自动登录）")
        opts2.addWidget(self.ed_erp_password)

        opts2.addStretch(1)
        btn_save_cfg = QPushButton("保存配置")
        btn_save_cfg.clicked.connect(self._save_ui_to_cfg)
        opts2.addWidget(btn_save_cfg)
        grid.addLayout(opts2, 3, 0, 1, 6)

        root.addWidget(cfg_card)

        # 操作工具栏
        toolbar = QHBoxLayout()
        self.btn_scan = QPushButton("1. 扫描原发票")
        self.btn_scan.clicked.connect(self._on_scan)

        self.btn_start = QPushButton("2. 开始核对 / 纠错")
        self.btn_start.setObjectName("Primary")
        self.btn_start.clicked.connect(self._on_start)

        self.btn_pause = QPushButton("暂停")
        self.btn_pause.setEnabled(False)
        self.btn_pause.clicked.connect(self._on_pause_toggle)

        self.btn_stop = QPushButton("终止")
        self.btn_stop.setObjectName("Danger")
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self._on_stop)

        self.btn_export = QPushButton("3. 导出 DOCX 报告")
        self.btn_export.clicked.connect(self._on_export_docx)

        self.btn_open_out = QPushButton("打开输出目录")
        self.btn_open_out.clicked.connect(self._on_open_output)

        for b in (self.btn_scan, self.btn_start, self.btn_pause, self.btn_stop, self.btn_export, self.btn_open_out):
            toolbar.addWidget(b)
        toolbar.addStretch(1)

        self.lbl_summary = QLabel("未扫描")
        self.lbl_summary.setObjectName("SubTitle")
        toolbar.addWidget(self.lbl_summary)
        root.addLayout(toolbar)

        # 中央左右 50% / 50% 分栏：左侧发票清单 + 右侧实时运行日志（支持左右拖拽调宽）
        self.splitter = QSplitter(Qt.Orientation.Horizontal)

        self.tbl_invoices = QTableWidget(0, 9)
        self.tbl_invoices.setHorizontalHeaderLabels([
            "选中", "原发票文件名", "ERP 凭证号", "发票号", "方向/转正", "成本中心", "状态", "差异项", "已修正"
        ])
        self.tbl_invoices.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.tbl_invoices.horizontalHeader().setStretchLastSection(False)
        self.tbl_invoices.setColumnWidth(0, 46)
        self.tbl_invoices.setColumnWidth(1, 180)
        self.tbl_invoices.setColumnWidth(2, 130)
        self.tbl_invoices.setColumnWidth(3, 110)
        self.tbl_invoices.setColumnWidth(4, 72)
        self.tbl_invoices.setColumnWidth(5, 80)
        self.tbl_invoices.setColumnWidth(6, 72)
        self.tbl_invoices.setColumnWidth(7, 56)
        self.tbl_invoices.setColumnWidth(8, 56)
        self.tbl_invoices.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_invoices.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_invoices.setToolTip("双击任意一行打开右侧「单票 13 项核对明细」抽屉")
        self.tbl_invoices.cellDoubleClicked.connect(self._on_row_double_clicked)
        self.tbl_invoices.itemChanged.connect(self._on_check_changed)     # 勾选一变立刻重扫（2026-12-06）
        self.splitter.addWidget(self.tbl_invoices)

        # 右侧：进度条 + 实时日志区
        log_card = QFrame()
        log_card.setObjectName("Card")
        log_layout = QVBoxLayout(log_card)
        log_layout.setContentsMargins(10, 8, 10, 8)
        log_layout.setSpacing(6)

        log_head = QHBoxLayout()
        lbl_log_title = QLabel("实时运行日志（双击左侧任意发票行可打开侧边核对抽屉）")
        lbl_log_title.setObjectName("Section")
        log_head.addWidget(lbl_log_title, 1)
        btn_clear_log = QPushButton("清空日志")
        btn_clear_log.clicked.connect(lambda: self.txt_log.clear())
        log_head.addWidget(btn_clear_log)
        log_layout.addLayout(log_head)

        self.progress = QProgressBar()
        self.progress.setTextVisible(True)
        self.progress.setValue(0)
        log_layout.addWidget(self.progress)

        self.txt_log = QPlainTextEdit()
        self.txt_log.setReadOnly(True)
        log_layout.addWidget(self.txt_log, 1)

        self.splitter.addWidget(log_card)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([540, 540])
        root.addWidget(self.splitter, 1)

        self.setCentralWidget(central)
        self.drawer = InvoiceDetailDrawer(central)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "drawer") and self.drawer.isVisible():
            self.drawer.sync_geometry()

    def _log(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        line = f"[{ts}] {msg}"
        self.txt_log.appendPlainText(line)
        try:
            append_text(self.cfg.resolved_output_dir() / "gui-live.log", line + "\n")
        except Exception:
            pass

    def _pick_dir(self, target: QLineEdit, title: str) -> None:
        start = target.text().strip() or str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, title, start)
        if chosen:
            target.setText(chosen)
            self._save_ui_to_cfg(silent=True)

    def _load_cfg_to_ui(self) -> None:
        self.ed_invoices.setText(self.cfg.invoices_dir)
        self.ed_ref.setText(self.cfg.reference_dir)
        self.ed_output.setText(self.cfg.output_dir)
        self.ed_reuse.setText(self.cfg.reuse_project_dir)
        self.ed_prefix.setText(self.cfg.voucher_prefix)
        self.ed_month.setText(self.cfg.target_month)
        idx = self.cmb_mode.findData(self.cfg.mode)
        if idx >= 0:
            self.cmb_mode.setCurrentIndex(idx)
        self.ed_erp_user_id.setText(self.cfg.erp_user_id)
        self.ed_erp_password.setText(self.cfg.erp_password)
        self.chk_cc.setChecked(self.cfg.check_cost_center)
        self.chk_lines.setChecked(self.cfg.auto_fix_lines)

    def _save_ui_to_cfg(self, silent: bool = False) -> None:
        self.cfg.invoices_dir = self.ed_invoices.text().strip()
        self.cfg.reference_dir = self.ed_ref.text().strip()
        self.cfg.output_dir = self.ed_output.text().strip()
        self.cfg.reuse_project_dir = self.ed_reuse.text().strip()
        self.cfg.voucher_prefix = self.ed_prefix.text().strip()
        self.cfg.target_month = self.ed_month.text().strip()
        self.cfg.mode = str(self.cmb_mode.currentData() or InspectMode.AUDIT_ONLY.value)
        self.cfg.erp_user_id = self.ed_erp_user_id.text().strip()
        self.cfg.erp_password = self.ed_erp_password.text()
        self.cfg.check_cost_center = self.chk_cc.isChecked()
        self.cfg.auto_fix_lines = self.chk_lines.isChecked()
        save_config(self.cfg, self._config_dir)
        self._check_reuse_status()
        if not silent:
            self._log("配置已保存。")

    def _check_reuse_status(self) -> None:
        bridge = QuickDiceBridge(self.cfg.resolved_reuse_project())
        st = bridge.status()
        if st.src_available and st.scripts_available:
            self.lbl_reuse.setText(f"已连接复用项目：{st.project_dir}（识别 / 参考表 / ERP 驱动可用）")
        else:
            self.lbl_reuse.setText(f"未检测到完整复用项目：{st.project_dir}（请检查路径）")

    def _on_check_network(self) -> None:
        diag = diagnose_network()
        self._log(f"[网络检查] {diag.detail}")
        QMessageBox.information(self, "网络与 Radmin LAN 状态", diag.detail)

    def _on_scan(self) -> None:
        self._save_ui_to_cfg(silent=True)
        inv_dir = self.cfg.invoices_dir
        if not inv_dir or not Path(inv_dir).is_dir():
            QMessageBox.warning(self, "提示", "请先选择有效的「原发票目录」。")
            return

        pdfs = scan_invoice_pdfs(inv_dir)
        bridge = QuickDiceBridge(self.cfg.resolved_reuse_project())
        entry_cache = bridge.load_entry_data()
        cc_list = load_cost_centers(self.cfg.reference_dir)
        self._scan_ctx = (bridge, entry_cache, cc_list)      # 单张重扫复用

        # 重扫保留已有勾选（按文件路径认，2026-12-06：原来重扫会把勾选全部重置成默认）
        kept = {}
        for r in range(self.tbl_invoices.rowCount()):
            item = self.tbl_invoices.item(r, 0)
            if item is not None and r < len(self._items):
                kept[str(self._items[r].pdf_path).lower()] = item.checkState()

        self._items.clear()
        self._results.clear()
        self.tbl_invoices.blockSignals(True)
        try:
            self.tbl_invoices.setRowCount(0)
            self.drawer.hide()
            for p in pdfs:
                exp = build_expected_for_pdf(p, self.cfg, bridge, entry_cache=entry_cache, cost_centers=cc_list)
                self._items.append(exp)
                self._append_invoice_row(exp)
                state = kept.get(str(exp.pdf_path).lower())
                if state is not None:
                    self.tbl_invoices.item(self.tbl_invoices.rowCount() - 1, 0).setCheckState(state)
        finally:
            self.tbl_invoices.blockSignals(False)
        self._synced_checks = self._check_states()
        self._refresh_summary()

        recognized_n = sum(1 for x in self._items if x.recognized)
        vno_n = sum(1 for x in self._items if x.voucher_no)
        self._log(f"扫描完成：共 {len(self._items)} 张 PDF（含凭证号 {vno_n} 张，命中已有识别数据 {recognized_n} 张）。")

    def _append_invoice_row(self, exp: InvoiceExpected) -> None:
        row = self.tbl_invoices.rowCount()
        self.tbl_invoices.insertRow(row)

        chk_item = QTableWidgetItem()
        chk_item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        chk_item.setCheckState(Qt.CheckState.Checked if exp.voucher_no else Qt.CheckState.Unchecked)
        self.tbl_invoices.setItem(row, 0, chk_item)
        self._set_row_cells(row, exp)

    def _set_row_cells(self, row: int, exp: InvoiceExpected) -> None:
        """填一行（除勾选框外）：扫描时用，单张重扫刷新时也用。"""
        self.tbl_invoices.setItem(row, 1, QTableWidgetItem(exp.filename))
        vno_label = exp.voucher_no or "未解析"
        if exp.voucher_source == "suffix_expanded":
            vno_label += " (后缀补全)"
        self.tbl_invoices.setItem(row, 2, QTableWidgetItem(vno_label))
        self.tbl_invoices.setItem(row, 3, QTableWidgetItem(exp.invoice_no or "-"))

        orient_txt = f"{exp.reading_direction.upper()}"
        if exp.rotation_applied:
            orient_txt += f" / 转正{exp.rotation_applied}°"
        self.tbl_invoices.setItem(row, 4, QTableWidgetItem(orient_txt))

        cc_txt = exp.cost_center or ("跳过" if exp.cost_center_skip_reason else "-")
        self.tbl_invoices.setItem(row, 5, QTableWidgetItem(cc_txt))
        self.tbl_invoices.setItem(row, 6, QTableWidgetItem("待核对"))
        self.tbl_invoices.setItem(row, 7, QTableWidgetItem("-"))
        self.tbl_invoices.setItem(row, 8, QTableWidgetItem("-"))

    # ---------- 勾选实时生效（2026-12-06 用户要求：点一下勾选立刻重新扫描） ----------
    def _check_states(self) -> dict[int, bool]:
        out = {}
        for r in range(self.tbl_invoices.rowCount()):
            item = self.tbl_invoices.item(r, 0)
            if item is not None:
                out[r] = item.checkState() == Qt.CheckState.Checked
        return out

    def _selected_rows(self) -> list[tuple[int, InvoiceExpected]]:
        return [(r, self._items[r]) for r, on in self._check_states().items() if on and r < len(self._items)]

    def _refresh_summary(self) -> None:
        recognized_n = sum(1 for x in self._items if x.recognized)
        vno_n = sum(1 for x in self._items if x.voucher_no)
        sel_n = len(self._selected_rows())
        self.lbl_summary.setText(
            f"共 {len(self._items)} 张 ｜ 已勾选 {sel_n} 张 ｜ 有凭证号 {vno_n} 张 ｜ 已命中识别缓存 {recognized_n} 张")

    def _on_check_changed(self, item) -> None:
        if item is None or item.column() != 0:
            return
        # 防抖 0.3s：全选 / 全不选会一连串触发，合并成一次
        timer = getattr(self, "_check_timer", None)
        if timer is None:
            timer = self._check_timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(300)
            timer.timeout.connect(self._apply_check_change)
        timer.start()

    def _rescan_row(self, row: int) -> None:
        """重新扫描一张：文件还在不在、文件名认出的凭证号 / 票号、识别缓存，刷新这一行。"""
        if row >= len(self._items):
            return
        old = self._items[row]
        path = Path(old.pdf_path)
        if not path.is_file():
            self.tbl_invoices.setItem(row, 6, QTableWidgetItem("文件已不在"))
            self._log(f"[勾选] {old.filename} 原文件已不在（改名或挪走了），请点「扫描」整目录重扫")
            return
        ctx = getattr(self, "_scan_ctx", None)
        if ctx is None:
            bridge = QuickDiceBridge(self.cfg.resolved_reuse_project())
            ctx = self._scan_ctx = (bridge, bridge.load_entry_data(), load_cost_centers(self.cfg.reference_dir))
        bridge, entry_cache, cc_list = ctx
        try:
            new = build_expected_for_pdf(path, self.cfg, bridge, entry_cache=entry_cache, cost_centers=cc_list)
        except Exception as exc:
            self._log(f"[勾选] 重新扫描 {old.filename} 失败：{exc}")
            return
        self._items[row] = new
        self.tbl_invoices.blockSignals(True)
        try:
            self._set_row_cells(row, new)
        finally:
            self.tbl_invoices.blockSignals(False)

    def _apply_check_change(self) -> None:
        now = self._check_states()
        before = getattr(self, "_synced_checks", None)
        if not before or set(before) != set(now):
            # 还没有基准（表格刚被别处整体填过）：只记基准，不逐张重扫
            self._synced_checks = now
            self._refresh_summary()
            return
        changed = [r for r, on in now.items() if before.get(r) != on]
        if len(changed) <= 10:
            for r in changed:
                self._rescan_row(r)
        else:
            self._log(f"[勾选] 一次改了 {len(changed)} 张（全选 / 全不选），只同步勾选不逐张重扫；需要时点「扫描」整目录重扫")
        self._synced_checks = now
        self._refresh_summary()
        worker = getattr(self, "_worker", None)
        if worker is not None and worker.isRunning() and hasattr(worker, "update_selection"):
            added, removed = worker.update_selection(self._selected_rows())
            names = lambda rows: "、".join(self._items[r].voucher_no or self._items[r].filename for r in rows[:5])
            parts = ([f"新勾选 {names(added)}（排到最后）"] if added else []) + \
                    ([f"取消 {names(removed)}（还没轮到就跳过）"] if removed else [])
            if parts:
                self._log(f"[勾选] {'；'.join(parts)}，已同步给正在跑的核对")
        elif changed:
            self._log(f"[勾选] 已重新扫描 {len(changed)} 张，当前勾选 {sum(1 for v in now.values() if v)} 张")

    def _on_start(self) -> None:
        self._save_ui_to_cfg(silent=True)
        selected: list[tuple[int, InvoiceExpected]] = []
        for r in range(self.tbl_invoices.rowCount()):
            item = self.tbl_invoices.item(r, 0)
            if item and item.checkState() == Qt.CheckState.Checked:
                selected.append((r, self._items[r]))

        if not selected:
            QMessageBox.warning(self, "提示", "请先扫描并勾选至少一张要核对的发票。")
            return
        if problem := QuickDiceBridge(self.cfg.resolved_reuse_project()).screen_problem():
            QMessageBox.warning(self, "屏幕设置不对，不能开始", problem)
            return

        self.progress.setMaximum(len(selected))
        self.progress.setValue(0)
        self._set_running(True)

        self._synced_checks = self._check_states()
        self._worker = InspectWorker(self.cfg, selected)
        self._worker.log_signal.connect(self._log)
        self._worker.progress_signal.connect(lambda done, total: self.progress.setValue(done))
        self._worker.item_done_signal.connect(self._on_item_done)
        self._worker.finished_signal.connect(self._on_finished)
        self._worker.start()

    def _on_pause_toggle(self) -> None:
        if not self._worker:
            return
        self._paused = not self._paused
        self._worker.set_paused(self._paused)
        self.btn_pause.setText("继续" if self._paused else "暂停")
        self._log("[暂停] 用户已暂停任务。" if self._paused else "[继续] 用户恢复任务。")

    def _on_stop(self) -> None:
        if self._worker:
            self._worker.request_stop()
            self._log("[终止] 正在停止当前任务...")

    def _on_item_done(self, row: int, res: InspectResult) -> None:
        self._results[row] = res
        st_item = QTableWidgetItem(res.overall_status)
        if res.overall_status == "通过":
            st_item.setForeground(QColor("#1E7E34"))
        elif res.overall_status == "已自动纠错":
            st_item.setForeground(QColor("#0D6EFD"))
        else:
            st_item.setForeground(QColor("#C82333"))
        self.tbl_invoices.setItem(row, 6, st_item)
        self.tbl_invoices.setItem(row, 7, QTableWidgetItem(str(res.mismatch_count())))
        self.tbl_invoices.setItem(row, 8, QTableWidgetItem(str(res.fixed_count())))
        # 每跑完一张立刻落盘，方便实时监控与断点续跑
        try:
            res_map = load_results_map(self.cfg.resolved_output_dir())
            res_map[res.voucher_no or Path(res.pdf_path).name] = res
            save_results_map(res_map, self.cfg.resolved_output_dir())
        except Exception:
            pass
        if self.drawer.isVisible() and self.tbl_invoices.currentRow() == row:
            self._open_drawer_for_row(row)

    def _on_finished(self, results: list[InspectResult]) -> None:
        self._set_running(False)
        self._log(f"本批核对结束，共处理 {len(results)} 张发票。")
        if results:
            res_map = load_results_map(self.cfg.resolved_output_dir())
            for r in results:
                res_map[r.voucher_no or Path(r.pdf_path).name] = r
            save_results_map(res_map, self.cfg.resolved_output_dir())
            self._export_docx_auto(results)

    def _set_running(self, running: bool) -> None:
        self.btn_scan.setEnabled(not running)
        self.btn_start.setEnabled(not running)
        self.btn_pause.setEnabled(running)
        self.btn_stop.setEnabled(running)
        if not running:
            self._paused = False
            self.btn_pause.setText("暂停")

    def _on_row_double_clicked(self, row: int, _col: int) -> None:
        if row >= 0:
            self._open_drawer_for_row(row)

    def _open_drawer_for_row(self, row: int) -> None:
        exp = self._items[row] if 0 <= row < len(self._items) else None
        res = self._results.get(row)
        self.drawer.show_invoice(exp, res)

    def _export_docx_auto(self, results: list[InspectResult]) -> Path | None:
        out_dir = self.cfg.resolved_output_dir()
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        is_mode1 = str(self.cfg.mode) == InspectMode.AUDIT_ONLY.value
        out_file = out_dir / (f"QuickDice-模式1核对简报-{ts}.docx" if is_mode1 else f"QuickDice-核对报告-{ts}.docx")
        mode_label = self.cmb_mode.currentText()
        try:
            if is_mode1:
                saved = generate_mode1_summary_docx(results, out_file)
                self._log(f"[模式1简报] 已自动生成简明核对文档：{saved}")
            else:
                saved = generate_docx_report(results, out_file, mode_label=mode_label)
                self._log(f"[报告] 已自动生成 DOCX 报告：{saved}")
            return saved
        except Exception as exc:
            self._log(f"[错误] 生成 DOCX 报告失败：{exc}")
            return None

    def _on_export_docx(self) -> None:
        results = [self._results[i] for i in sorted(self._results)]
        if not results:
            QMessageBox.information(self, "提示", "当前还没有核对结果，请先运行核对。")
            return
        default_dir = str(self.cfg.resolved_output_dir())
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        is_mode1 = str(self.cmb_mode.currentData() or self.cfg.mode) == InspectMode.AUDIT_ONLY.value
        default_name = f"QuickDice-模式1核对简报-{ts}.docx" if is_mode1 else f"QuickDice-核对报告-{ts}.docx"
        path, _ = QFileDialog.getSaveFileName(
            self,
            "导出模式 1 核对简报" if is_mode1 else "导出 DOCX 核对报告",
            str(Path(default_dir) / default_name),
            "Word 文档 (*.docx)",
        )
        if not path:
            return
        try:
            if is_mode1:
                saved = generate_mode1_summary_docx(results, path)
                self._log(f"[模式1简报] 已导出简明核对文档：{saved}")
            else:
                saved = generate_docx_report(results, path, mode_label=self.cmb_mode.currentText())
                self._log(f"[报告] 已导出 DOCX 报告：{saved}")
            QMessageBox.information(self, "导出成功", f"已保存到：\n{saved}")
        except Exception as exc:
            QMessageBox.critical(self, "导出失败", str(exc))

    def _on_open_output(self) -> None:
        out_dir = self.cfg.resolved_output_dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(out_dir))
        except Exception as exc:
            QMessageBox.warning(self, "提示", f"无法打开目录：{exc}")

"""QuickDice AI Released — PySide6 桌面工作台主窗口（单模式：9 项全对即自动发布）。"""
from __future__ import annotations


from datetime import datetime
from pathlib import Path
import threading

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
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

from ..ai_reader import recognize_invoice_pdf
from ..bridge import QuickDiceBridge
from ..config import ReleaseConfig, load_config, save_config
from ..erp_releaser import NON_TARGET_MONTH_MARK, ErpReleaser
from ..expected import apply_recognition_to_expected, build_expected_for_pdf, load_cost_centers, scan_invoice_pdfs
from ..ledger import ReleaseLedger
from ..models import InvoiceExpected, ReleaseResult
from ..network_guard import diagnose_network, ensure_radmin_lan_started
from ..paths import DEFAULT_CONFIG_DIR, append_text
from ..report_docx import generate_release_docx_report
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
    background-color: #15803D;
    border-color: #15803D;
    color: #FFFFFF;
    font-weight: 600;
}
QPushButton#Primary:hover { background-color: #166534; }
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
"""


class ScanWorker(QThread):
    """后台扫描原发票目录，避免 600+ PDF 阻塞界面导致未响应。"""

    done = Signal(list, int, int)  # (expected_items, cached_cnt, cc_cnt)
    failed = Signal(str)

    def __init__(self, cfg: ReleaseConfig):
        super().__init__()
        self.cfg = cfg

    def run(self) -> None:
        try:
            pdfs = scan_invoice_pdfs(self.cfg.invoices_dir)
            bridge = QuickDiceBridge(self.cfg.resolved_reuse_project(), self.cfg.resolved_inspect_project())
            entry_cache = bridge.load_entry_data()
            cc_list = load_cost_centers(self.cfg.reference_dir)
            items = [
                build_expected_for_pdf(
                    p,
                    self.cfg,
                    bridge,
                    entry_cache=entry_cache,
                    cost_centers=cc_list,
                    check_orientation=False,
                )
                for p in pdfs
            ]
            save_expected_list(items, self.cfg.resolved_output_dir())
            cached_cnt = sum(1 for x in items if x.recognized)
            self.done.emit(items, cached_cnt, len(cc_list))
        except Exception as exc:
            self.failed.emit(f"{type(exc).__name__}: {exc}")


class ReleaseWorker(QThread):
    log_line = Signal(str)
    progress = Signal(int, int)
    item_done = Signal(int, object)  # (row_index, ReleaseResult)
    finished_all = Signal(list, str)  # (results, docx_path)

    def __init__(
        self,
        cfg: ReleaseConfig,
        items: list[tuple[int, InvoiceExpected]],
    ):
        super().__init__()
        self.cfg = cfg
        self.items = list(items)
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._pause_event.set()
        # 实时勾选（2026-12-06）：界面线程改、后台线程读，加锁
        self._sel_lock = threading.Lock()
        self._selected = {r for r, _ in self.items}
        self._latest = {r: e for r, e in self.items}
        self._stop_acked = False
        self._releaser = None
        self._stop_cls: type[BaseException] = RuntimeError

    def request_stop(self) -> None:
        self._stop_event.set()
        self._pause_event.set()

    def update_selection(self, rows: list[tuple[int, InvoiceExpected]]) -> tuple[list[int], list[int]]:
        """界面勾选变化：取消的还没轮到就跳过，新勾选的排到最后。返回 (新加的行, 取消的行)。"""
        with self._sel_lock:
            now = {r for r, _ in rows}
            added = sorted(now - self._selected)
            removed = sorted(self._selected - now)
            queued = {r for r, _ in self.items}
            for r, e in rows:
                self._latest[r] = e
                if r not in queued:
                    self.items.append((r, e))
            self._selected = now
        return added, removed

    def _input_gate(self) -> None:
        """登记给共用键鼠层（QuickDice-AI-Project/scripts/keys.py，2026-12-06）：每次点鼠标、敲键盘之前调用。
        暂停 → 在这里等；终止 → 抛一次 StopRequested（之后放行，让发布器 Back 退出、不发布）。
        已点过 Post to Ledgers（过账不可撤回）→ 绝不打断，让这张走完。"""
        self._pause_event.wait()
        posted = bool(getattr(self._releaser, "_post_clicked", False))
        if self._stop_event.is_set() and not self._stop_acked and not posted:
            self._stop_acked = True
            raise self._stop_cls("用户点了终止")

    def toggle_pause(self, paused: bool) -> None:
        if paused:
            self._pause_event.clear()
        else:
            self._pause_event.set()

    def _pause_check(self) -> None:
        self._pause_event.wait()

    def run(self) -> None:
        bridge = QuickDiceBridge(self.cfg.resolved_reuse_project(), self.cfg.resolved_inspect_project())
        erp_mod = bridge.import_module("erp_entry")
        ledger = ReleaseLedger(self.cfg.resolved_output_dir())
        releaser = ErpReleaser(
            cfg=self.cfg,
            bridge=bridge,
            log_fn=self.log_line.emit,
            stop_check=self._stop_event.is_set,
            pause_check=self._pause_check,
        )
        self._releaser = releaser
        keys_mod = getattr(erp_mod, "keys", None)
        if keys_mod is not None and hasattr(keys_mod, "set_gate"):
            self._stop_cls = keys_mod.StopRequested
            keys_mod.set_gate(self._input_gate)

        # 开工前守护 Radmin LAN 切前台不收起，再切回 Register
        self.log_line.emit("[开工准备] 检查后台 Radmin LAN 与网络状态...")
        try:
            ensure_radmin_lan_started(erp_entry_mod=erp_mod, log_fn=self.log_line.emit)
        except BaseException as exc:                    # StopRequested：开工前就点了终止
            if type(exc).__name__ != "StopRequested":
                raise
            self.log_line.emit("[终止] 已在键鼠动作前停下（还没开始发布）")

        results: list[ReleaseResult] = []
        total = len(self.items)
        consecutive_no_erp = 0
        consecutive_fail = 0
        try:
            self._prev_results = dict(load_results_map(self.cfg.resolved_output_dir()))
        except Exception:
            self._prev_results = {}

        for idx, (row_idx, exp) in enumerate(self.items, start=1):
            self._pause_check()
            if self._stop_event.is_set():
                self.log_line.emit("[终止] 已收到停止指令，结束当前批次")
                break
            total = len(self.items)
            with self._sel_lock:
                still = row_idx in self._selected
                exp = self._latest.get(row_idx, exp)
            if not still:
                self.log_line.emit(f"[勾选] ({idx}/{total}) {exp.voucher_no or exp.filename} 已取消勾选，跳过")
                self.progress.emit(idx, total)
                continue

            key = exp.voucher_no or Path(exp.pdf_path).name
            if ledger.is_released(key):
                self.log_line.emit(f"[记忆跳过] ({idx}/{total}) {key} 台账记录已发布，跳过不重复处理")
                self.progress.emit(idx, total)
                continue
            if not getattr(self.cfg, "recheck_blocked", True):
                prev = self._prev_results.get(key)
                if prev is not None and prev.overall_status == "核对不通过-未发布":
                    self.log_line.emit(f"[跳过重核] ({idx}/{total}) {key} 上次已判核对不通过（已写进报告），本次不重核")
                    self.progress.emit(idx, total)
                    continue

            self.log_line.emit(f"========== ({idx}/{total}) 开始处理 {exp.voucher_no or exp.filename} ==========")
            # 若尚未识别票面发票号/日期，自动调用视觉模型（优先命中共享缓存）
            if not exp.recognized or not exp.invoice_date or not exp.invoice_no:
                try:
                    self.log_line.emit(f"[读原发票] 读取 {exp.filename} 的票面发票号与日期...")
                    rec = recognize_invoice_pdf(
                        exp.pdf_path,
                        exp.pdf_sha256,
                        self.cfg.resolved_output_dir(),
                        bridge,
                    )
                    apply_recognition_to_expected(exp, rec, self.cfg)
                    self.log_line.emit(
                        f"[读原发票] 完成：发票号={exp.invoice_no or '空'} | 票面日期={exp.invoice_date or '空'}"
                    )
                except Exception as exc:
                    self.log_line.emit(f"[读原发票失败] {exp.filename}：{exc}")
                    res = ReleaseResult(
                        voucher_no=exp.voucher_no,
                        invoice_no=exp.invoice_no,
                        pdf_path=exp.pdf_path,
                        overall_status="失败",
                        error=f"读取原发票失败：{exc}",
                        checked_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    )
                    ledger.record(res)
                    results.append(res)
                    self.item_done.emit(row_idx, res)
                    self.progress.emit(idx, total)
                    continue

            # 只发布目标月份（如 2026-10）的凭证：凭证日期为空或不在目标月份一律跳过，不碰 ERP
            month = (self.cfg.target_month or "").strip()
            if month and not (exp.voucher_date or "").startswith(month):
                self.log_line.emit(
                    f"[月份跳过] ({idx}/{total}) {key} 凭证日期={exp.voucher_date or '空'} 不属于 {month}，不发布"
                )
                self.progress.emit(idx, total)
                continue

            res = releaser.release_one(exp)
            ledger.record(res)
            results.append(res)
            self.item_done.emit(row_idx, res)
            self.progress.emit(idx, total)
            self.log_line.emit(f"[结果] ({idx}/{total}) {key} → {res.overall_status} {res.error or ''}".rstrip())

            # ERP 里凭证日期不在目标月份（例如刚录入、尚未确认的 11 月票）→ 整批暂停，绝不往下发
            if NON_TARGET_MONTH_MARK in (res.error or ""):
                self.log_line.emit(f"[熔断停止] {key} 在 ERP 里不是 {self.cfg.target_month} 的凭证，整批已暂停，等人工确认")
                break

            # 发布异常 = 已点过 Post to Ledgers 但没确认成功，可能停在半路：立刻停下等人工核对
            if res.overall_status == "发布异常":
                self.log_line.emit(f"[熔断停止] {key} 发布异常（可能发布到一半），已主动停止，请人工核对 ERP")
                break

            # 连续 3 张未检测到 ERP Register 窗口 → 主动熔断防空跑
            if res.error and "VAT Purchase Register" in res.error:
                consecutive_no_erp += 1
                if consecutive_no_erp >= 3:
                    self.log_line.emit("[熔断停止] 连续 3 张未检测到 ERP VAT Purchase Register 窗口，已主动停止")
                    break
            else:
                consecutive_no_erp = 0

            # 连续 3 张「失败」（打不开、断库、异常等）→ 熔断，避免在坏环境里空跑
            if res.overall_status == "失败":
                consecutive_fail += 1
                if consecutive_fail >= 3:
                    self.log_line.emit("[熔断停止] 连续 3 张处理失败，已主动停止，请检查 ERP / 网络后再继续")
                    break
            else:
                consecutive_fail = 0

        docx_path = ""
        if results:
            ts = datetime.now().strftime("%Y%m%d-%H%M%S")
            out_file = self.cfg.resolved_output_dir() / f"QuickDice-发布报告-{ts}.docx"
            try:
                # 报告汇总全部已保存的发布结果（中途停过、重启过也是一份完整报告），本批结果覆盖旧记录
                all_results = dict(load_results_map(self.cfg.resolved_output_dir()))
                for r in results:
                    all_results[r.voucher_no or Path(r.pdf_path).name] = r
                order = {(x.voucher_no or Path(x.pdf_path).name): i for i, (_row, x) in enumerate(self.items)}
                def _sort_key(r: ReleaseResult) -> tuple[int, str]:
                    k = r.voucher_no or Path(r.pdf_path).name
                    return (order.get(k, -1), k)  # 本批之前跑过的排在前面（按凭证号），本批按原发票目录顺序

                report_items = sorted(all_results.values(), key=_sort_key)
                generate_release_docx_report(report_items, out_file)
                docx_path = str(out_file)
                self.log_line.emit(f"[报告] 已生成中文 DOCX 发布报告：{docx_path}")
            except Exception as exc:
                self.log_line.emit(f"[警告] 生成 DOCX 报告失败：{exc}")

        if keys_mod is not None and hasattr(keys_mod, "set_gate"):
            keys_mod.set_gate(None)
        self.finished_all.emit(results, docx_path)


class ReleaseMainWindow(QMainWindow):
    """QuickDice AI Released 主窗口。"""

    def __init__(self, config_dir: Path | None = None):
        super().__init__()
        self.config_dir = config_dir or DEFAULT_CONFIG_DIR
        self.cfg: ReleaseConfig = load_config(self.config_dir)
        self.expected_items: list[InvoiceExpected] = []
        self.results_map: dict[str, ReleaseResult] = {}
        self.worker: ReleaseWorker | None = None
        self.scan_worker: ScanWorker | None = None
        self._paused = False

        self.setWindowTitle("QuickDice AI Released — 采购发票 9 项核对与自动发布助手")
        self.setMinimumSize(780, 520)
        self.setStyleSheet(APP_STYLESHEET)

        self._build_ui()
        self._fit_to_screen()
        self._load_persisted_state()

    def _fit_to_screen(self) -> None:
        """与 QuickDice-AI-inspect 保持一致：窗口完全落在主屏可用区域内，居中显示不溢出。"""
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

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        # 顶栏标题
        hdr = QHBoxLayout()
        title_box = QVBoxLayout()
        lbl_t = QLabel("QuickDice AI Released — 发票发布助手")
        lbl_t.setObjectName("Title")
        lbl_s = QLabel("单模式严格发布：逐票核对 9 项（发票号 / 5 日期 / 采购帐户 / 成本中心 / PDF 附件），全对自动 Post to Ledgers，有错拦截不改数据")
        lbl_s.setObjectName("SubTitle")
        lbl_s.setWordWrap(True)
        title_box.addWidget(lbl_t)
        title_box.addWidget(lbl_s)
        hdr.addLayout(title_box, 1)

        btn_net = QPushButton("检查网络 / Radmin")
        btn_net.clicked.connect(self._on_check_network)
        hdr.addWidget(btn_net)
        root.addLayout(hdr)

        # 配置卡片（两排 2×2 目录 + 参数两行，与 QuickDice-AI-inspect 保持一致）
        cfg_card = QFrame()
        cfg_card.setObjectName("Card")
        grid = QGridLayout(cfg_card)
        grid.setContentsMargins(12, 10, 12, 10)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)

        self.ed_invoices, btn_inv = self._make_dir_widgets(self.cfg.invoices_dir, "选择原发票根目录", "选择原发票根目录（任意盘符）")
        self.ed_output, btn_out = self._make_dir_widgets(self.cfg.output_dir, "选择报告与缓存目录", "报告与缓存输出目录（任意盘符）")
        self.ed_reference, btn_ref = self._make_dir_widgets(self.cfg.reference_dir, "选择参考资料目录（可选）", "含 Cost-Centers.xlsx 的目录（可选）")
        self.ed_reuse, btn_reuse = self._make_dir_widgets(self.cfg.reuse_project_dir, "选择 QuickDice-AI-Project 目录", "留空自动查找录票程序")

        grid.addWidget(QLabel("原发票目录："), 0, 0)
        grid.addWidget(self.ed_invoices, 0, 1)
        grid.addWidget(btn_inv, 0, 2)
        grid.addWidget(QLabel("输出/报告目录："), 0, 3)
        grid.addWidget(self.ed_output, 0, 4)
        grid.addWidget(btn_out, 0, 5)

        grid.addWidget(QLabel("参考资料目录："), 1, 0)
        grid.addWidget(self.ed_reference, 1, 1)
        grid.addWidget(btn_ref, 1, 2)
        grid.addWidget(QLabel("复用主项目："), 1, 3)
        grid.addWidget(self.ed_reuse, 1, 4)
        grid.addWidget(btn_reuse, 1, 5)

        opts1 = QHBoxLayout()
        opts1.setSpacing(10)

        opts1.addWidget(QLabel("目标月份："))
        from .month_picker import YearMonthPicker
        self.ed_month = YearMonthPicker(self.cfg.target_month)   # 年份 + 12 个月下拉，读写仍是 YYYY-MM
        opts1.addWidget(self.ed_month)

        opts1.addWidget(QLabel("报税周期："))
        self.cb_period = QComboBox()
        # 用户 2026-12-05：不用「月报 / 季报」这些名称，按 1~12 个月选。
        # 存的值不变：1/3/12 个月仍是 monthly/quarterly/yearly（已有配置照用）；其余存 Nmonths。
        # 日期规则只看 monthly（跨月票凭证日期改成目标月 1 号），其余周期不改日期，与原来季报、年报一致
        for n in range(1, 13):
            self.cb_period.addItem(f"{n} 个月", {1: "monthly", 3: "quarterly", 12: "yearly"}.get(n, f"{n}months"))
        idx_p = self.cb_period.findData(self.cfg.reporting_period)
        if idx_p >= 0:
            self.cb_period.setCurrentIndex(idx_p)
        self.cb_period.setFixedWidth(84)
        opts1.addWidget(self.cb_period)

        opts1.addWidget(QLabel("凭证前缀："))
        self.ed_prefix = QLineEdit(self.cfg.voucher_prefix)
        self.ed_prefix.setFixedWidth(100)
        self.ed_prefix.setPlaceholderText("如 PUR-年份-")
        opts1.addWidget(self.ed_prefix)

        opts1.addWidget(QLabel("UserID："))
        self.ed_erp_user_id = QLineEdit(self.cfg.erp_user_id)
        self.ed_erp_user_id.setFixedWidth(105)
        self.ed_erp_user_id.setPlaceholderText("可选：掉线重登")
        self.ed_erp_user_id.setToolTip("可选：填写 QuickDice ERP 登录 User ID，掉线退回登录框时 AI 巡护可自动登录继续")
        opts1.addWidget(self.ed_erp_user_id)

        opts1.addWidget(QLabel("Password："))
        self.ed_erp_password = QLineEdit(self.cfg.erp_password)
        self.ed_erp_password.setFixedWidth(105)
        self.ed_erp_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.ed_erp_password.setPlaceholderText("可选密码")
        self.ed_erp_password.setToolTip("可选：填写 QuickDice ERP 登录密码（留空则掉线时不自动登录）")
        opts1.addWidget(self.ed_erp_password)

        opts1.addStretch(1)
        grid.addLayout(opts1, 2, 0, 1, 6)

        opts2 = QHBoxLayout()
        opts2.setSpacing(14)

        self.chk_cc = QCheckBox("核对成本中心（无表/不像自动跳过）")
        self.chk_cc.setChecked(self.cfg.check_cost_center)
        opts2.addWidget(self.chk_cc)

        self.chk_ribbon = QCheckBox("收起顶栏(Ribbon)")
        self.chk_ribbon.setChecked(self.cfg.minimize_ribbon)
        opts2.addWidget(self.chk_ribbon)

        self.chk_widen = QCheckBox("拉宽凭证号列")
        self.chk_widen.setChecked(self.cfg.widen_voucher_col)
        opts2.addWidget(self.chk_widen)

        opts2.addStretch(1)
        grid.addLayout(opts2, 3, 0, 1, 6)
        root.addWidget(cfg_card)

        # 操作按钮栏
        bar = QHBoxLayout()
        self.btn_scan = QPushButton("1. 扫描原发票")
        self.btn_scan.clicked.connect(self._on_scan)
        bar.addWidget(self.btn_scan)

        self.btn_select_all = QPushButton("全选未发布")
        self.btn_select_all.clicked.connect(self._on_select_unreleased)
        bar.addWidget(self.btn_select_all)

        self.btn_unselect = QPushButton("取消全选")
        self.btn_unselect.clicked.connect(self._on_unselect_all)
        bar.addWidget(self.btn_unselect)

        self.btn_start = QPushButton("2. 开始核对并发布")
        self.btn_start.setObjectName("Primary")
        self.btn_start.clicked.connect(self._on_start)
        bar.addWidget(self.btn_start)

        self.btn_pause = QPushButton("暂停")
        self.btn_pause.setEnabled(False)
        self.btn_pause.clicked.connect(self._on_pause)
        bar.addWidget(self.btn_pause)

        self.btn_stop = QPushButton("停止")
        self.btn_stop.setObjectName("Danger")
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self._on_stop)
        bar.addWidget(self.btn_stop)

        self.btn_export = QPushButton("导出 DOCX 报告")
        self.btn_export.clicked.connect(self._on_export_docx)
        bar.addWidget(self.btn_export)

        bar.addStretch(1)
        self.progress = QProgressBar()
        self.progress.setMaximumWidth(220)
        self.progress.setFormat("%v / %m")
        bar.addWidget(self.progress)
        root.addLayout(bar)

        # 主分栏：左发票列表，右实时日志（去掉右侧 9 项详情表，留出更宽的发票列表与日志区）
        splitter = QSplitter(Qt.Orientation.Horizontal)

        self.tbl_invoices = QTableWidget(0, 6)
        self.tbl_invoices.setHorizontalHeaderLabels(["选", "ERP 凭证号", "发票号", "文件夹", "发布状态", "说明"])
        self.tbl_invoices.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_invoices.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_invoices.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_invoices.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_invoices.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_invoices.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.tbl_invoices.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_invoices.itemChanged.connect(self._on_check_changed)     # 勾选一变立刻重扫（2026-12-06）
        splitter.addWidget(self.tbl_invoices)

        self.txt_log = QPlainTextEdit()
        self.txt_log.setReadOnly(True)
        splitter.addWidget(self.txt_log)
        splitter.setSizes([680, 400])
        root.addWidget(splitter, 1)

    def _make_dir_widgets(self, initial: str, dlg_title: str, placeholder: str = "") -> tuple[QLineEdit, QPushButton]:
        edit = QLineEdit(initial)
        if placeholder:
            edit.setPlaceholderText(placeholder)
        btn = QPushButton("浏览...")
        btn.clicked.connect(lambda: self._browse_dir(edit, dlg_title))
        return edit, btn

    def _browse_dir(self, edit: QLineEdit, title: str) -> None:
        chosen = QFileDialog.getExistingDirectory(self, title, edit.text().strip() or "")
        if chosen:
            edit.setText(chosen)
            self._sync_and_save_cfg()

    def _sync_and_save_cfg(self) -> ReleaseConfig:
        self.cfg.invoices_dir = self.ed_invoices.text().strip()
        self.cfg.reference_dir = self.ed_reference.text().strip()
        self.cfg.output_dir = self.ed_output.text().strip()
        self.cfg.reuse_project_dir = self.ed_reuse.text().strip()
        self.cfg.target_month = self.ed_month.text().strip()
        self.cfg.reporting_period = str(self.cb_period.currentData() or "monthly")
        self.cfg.voucher_prefix = self.ed_prefix.text().strip()
        self.cfg.erp_user_id = self.ed_erp_user_id.text().strip()
        self.cfg.erp_password = self.ed_erp_password.text()
        self.cfg.check_cost_center = self.chk_cc.isChecked()
        self.cfg.minimize_ribbon = self.chk_ribbon.isChecked()
        self.cfg.widen_voucher_col = self.chk_widen.isChecked()
        save_config(self.cfg, self.config_dir)
        return self.cfg

    def _append_log(self, msg: str) -> None:
        line = f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"
        self.txt_log.appendPlainText(line)
        append_text(self.cfg.resolved_output_dir() / "release-run.log", line + "\n")

    def _load_persisted_state(self) -> None:
        out_dir = self.cfg.resolved_output_dir()
        self.expected_items = load_expected_list(out_dir)
        self.results_map = load_results_map(out_dir)
        if self.expected_items:
            self._render_invoice_table()
            self._append_log(f"已载入上次扫描的 {len(self.expected_items)} 张发票与 {len(self.results_map)} 条发布记录")

    def _render_invoice_table(self) -> None:
        self.tbl_invoices.setUpdatesEnabled(False)
        self.tbl_invoices.blockSignals(True)
        try:
            self.tbl_invoices.setRowCount(len(self.expected_items))
            for row in range(len(self.expected_items)):
                self._update_invoice_row(row)
        finally:
            self.tbl_invoices.blockSignals(False)
            self.tbl_invoices.setUpdatesEnabled(True)
        self._synced_checks = self._check_states()

    # ---------- 勾选实时生效（2026-12-06 用户要求：点一下勾选立刻重新扫描） ----------
    def _check_states(self) -> dict[int, bool]:
        out = {}
        for r in range(self.tbl_invoices.rowCount()):
            item = self.tbl_invoices.item(r, 0)
            if item is not None:
                out[r] = item.checkState() == Qt.CheckState.Checked
        return out

    def _selected_rows(self) -> list[tuple[int, InvoiceExpected]]:
        return [(r, self.expected_items[r]) for r, on in self._check_states().items()
                if on and r < len(self.expected_items)]

    def _on_check_changed(self, item) -> None:
        if item is None or item.column() != 0:
            return
        timer = getattr(self, "_check_timer", None)      # 防抖 0.3s：选未发布 / 全不选会一连串触发
        if timer is None:
            timer = self._check_timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(300)
            timer.timeout.connect(self._apply_check_change)
        timer.start()

    def _rescan_row(self, row: int) -> None:
        """重新扫描一张：文件还在不在、文件名认出的凭证号 / 票号、识别缓存，刷新这一行（保留勾选）。"""
        if row >= len(self.expected_items):
            return
        old = self.expected_items[row]
        path = Path(old.pdf_path)
        if not path.is_file():
            self.tbl_invoices.setItem(row, 5, QTableWidgetItem("原文件已不在（改名或挪走），请点扫描整目录重扫"))
            return
        ctx = getattr(self, "_scan_ctx", None)
        if ctx is None:
            bridge = QuickDiceBridge(self.cfg.resolved_reuse_project(), self.cfg.resolved_inspect_project())
            ctx = self._scan_ctx = (bridge, bridge.load_entry_data(), load_cost_centers(self.cfg.reference_dir))
        bridge, entry_cache, cc_list = ctx
        try:
            new = build_expected_for_pdf(path, self.cfg, bridge, entry_cache=entry_cache,
                                         cost_centers=cc_list, check_orientation=False)
        except Exception as exc:
            self._append_log(f"[勾选] 重新扫描 {old.filename} 失败：{exc}")
            return
        self.expected_items[row] = new
        self.tbl_invoices.blockSignals(True)
        try:
            self._update_invoice_row(row)
        finally:
            self.tbl_invoices.blockSignals(False)

    def _apply_check_change(self) -> None:
        now = self._check_states()
        before = getattr(self, "_synced_checks", None)
        if not before or set(before) != set(now):
            self._synced_checks = now
            return
        changed = [r for r, on in now.items() if before.get(r) != on]
        if len(changed) <= 10:
            for r in changed:
                self._rescan_row(r)
        else:
            self._append_log(f"[勾选] 一次改了 {len(changed)} 张，只同步勾选不逐张重扫；需要时点扫描整目录重扫")
        self._synced_checks = self._check_states()
        worker = getattr(self, "worker", None)
        if worker is not None and worker.isRunning() and hasattr(worker, "update_selection"):
            added, removed = worker.update_selection(self._selected_rows())
            name = lambda r: self.expected_items[r].voucher_no or self.expected_items[r].filename
            parts = ([f"新勾选 {'、'.join(name(r) for r in added[:5])}（排到最后）"] if added else []) + \
                    ([f"取消 {'、'.join(name(r) for r in removed[:5])}（还没轮到就跳过）"] if removed else [])
            if parts:
                self._append_log(f"[勾选] {'；'.join(parts)}，已同步给正在跑的发布")
        elif changed:
            self._append_log(f"[勾选] 已重新扫描 {len(changed)} 张，当前勾选 {sum(1 for v in now.values() if v)} 张")

    def _update_invoice_row(self, row: int) -> None:
        if row < 0 or row >= len(self.expected_items):
            return
        exp = self.expected_items[row]
        key = exp.voucher_no or Path(exp.pdf_path).name
        res = self.results_map.get(key)
        status = res.overall_status if res else "待发布"
        is_done = status in ("已发布", "已发布(跳过)")

        old_chk = self.tbl_invoices.item(row, 0)
        chk_item = QTableWidgetItem()
        chk_item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        # 已发布的一律不勾；没发布的保留用户当前勾选（2026-12-06：原来每张处理完都重置勾选，用户改的不生效）
        if is_done:
            state = Qt.CheckState.Unchecked
        elif old_chk is not None:
            state = old_chk.checkState()
        else:
            state = Qt.CheckState.Checked
        chk_item.setCheckState(state)
        self.tbl_invoices.setItem(row, 0, chk_item)
        self.tbl_invoices.setItem(row, 1, QTableWidgetItem(exp.voucher_no or "(无凭证号)"))
        self.tbl_invoices.setItem(row, 2, QTableWidgetItem(exp.invoice_no or "-"))
        self.tbl_invoices.setItem(row, 3, QTableWidgetItem(exp.folder_name or "-"))

        st_item = QTableWidgetItem(status)
        if status == "已发布":
            st_item.setForeground(QColor("#15803D"))
        elif status == "已发布(跳过)":
            st_item.setForeground(QColor("#1D4ED8"))
        elif status in ("核对不通过-未发布", "发布异常", "失败"):
            st_item.setForeground(QColor("#DC2626"))
        self.tbl_invoices.setItem(row, 4, st_item)

        note = ""
        if res:
            note = res.error or ("；".join(res.actions_taken) if res.actions_taken else "")
        self.tbl_invoices.setItem(row, 5, QTableWidgetItem(note))

    def _on_check_network(self) -> None:
        diag = diagnose_network()
        QMessageBox.information(self, "网络与 Radmin LAN 状态", diag.detail)

    def _on_scan(self) -> None:
        cfg = self._sync_and_save_cfg()
        if not cfg.invoices_dir or not Path(cfg.invoices_dir).is_dir():
            QMessageBox.warning(self, "提示", "请先选择有效的原发票目录。")
            return
        self.btn_scan.setEnabled(False)
        self.btn_start.setEnabled(False)
        self._append_log("正在后台扫描原发票目录，请稍候...")
        self.scan_worker = ScanWorker(cfg)
        self.scan_worker.done.connect(self._on_scan_done)
        self.scan_worker.failed.connect(self._on_scan_failed)
        self.scan_worker.start()

    def _on_scan_done(self, items: list, cached_cnt: int, cc_cnt: int) -> None:
        self.btn_scan.setEnabled(True)
        self.btn_start.setEnabled(True)
        if not items:
            QMessageBox.information(self, "扫描结果", "该目录下未找到 PDF 发票文件。")
            return
        self.expected_items = items
        self._render_invoice_table()
        self._append_log(f"扫描完成：共 {len(items)} 张 PDF（命中已有缓存 {cached_cnt} 张，成本中心表 {cc_cnt} 条）")

    def _on_scan_failed(self, err: str) -> None:
        self.btn_scan.setEnabled(True)
        self.btn_start.setEnabled(True)
        self._append_log(f"[扫描异常] {err}")
        QMessageBox.warning(self, "扫描失败", err)

    def _on_select_unreleased(self) -> None:
        for row, exp in enumerate(self.expected_items):
            key = exp.voucher_no or Path(exp.pdf_path).name
            res = self.results_map.get(key)
            done = bool(res and res.overall_status in ("已发布", "已发布(跳过)"))
            item = self.tbl_invoices.item(row, 0)
            if item:
                item.setCheckState(Qt.CheckState.Unchecked if done else Qt.CheckState.Checked)

    def _on_unselect_all(self) -> None:
        for row in range(self.tbl_invoices.rowCount()):
            item = self.tbl_invoices.item(row, 0)
            if item:
                item.setCheckState(Qt.CheckState.Unchecked)

    def _on_start(self) -> None:
        cfg = self._sync_and_save_cfg()
        if not self.expected_items:
            QMessageBox.warning(self, "提示", "请先点击「1. 扫描原发票」。")
            return
        selected: list[tuple[int, InvoiceExpected]] = []
        for row, exp in enumerate(self.expected_items):
            chk = self.tbl_invoices.item(row, 0)
            if chk and chk.checkState() == Qt.CheckState.Checked:
                selected.append((row, exp))
        if not selected:
            QMessageBox.information(self, "提示", "请至少勾选 1 张未发布的发票。")
            return
        if problem := QuickDiceBridge(cfg.resolved_reuse_project(), cfg.resolved_inspect_project()).screen_problem():
            QMessageBox.warning(self, "屏幕设置不对，不能开始", problem)
            return

        self.progress.setMaximum(len(selected))
        self.progress.setValue(0)
        self.btn_start.setEnabled(False)
        self.btn_scan.setEnabled(False)
        self.btn_pause.setEnabled(True)
        self.btn_stop.setEnabled(True)
        self._paused = False
        self.btn_pause.setText("暂停")

        self.worker = ReleaseWorker(cfg, selected)
        self.worker.log_line.connect(self._append_log)
        self.worker.progress.connect(lambda cur, tot: (self.progress.setMaximum(tot), self.progress.setValue(cur)))
        self.worker.item_done.connect(self._on_item_done)
        self.worker.finished_all.connect(self._on_finished_all)
        self.worker.start()
        # 本程序窗口不能盖住 ERP：发布要按坐标点 ERP、读 ERP 输入框、点 ERP 弹窗
        # （2026-11-30 实测盖住时弹窗点不掉、字段读错）。开跑后最小化，看进度时再还原。
        self.showMinimized()

    def _on_item_done(self, row_idx: int, res: ReleaseResult) -> None:
        key = res.voucher_no or Path(res.pdf_path).name
        self.results_map[key] = res
        save_results_map(self.results_map, self.cfg.resolved_output_dir())
        save_expected_list(self.expected_items, self.cfg.resolved_output_dir())
        self._update_invoice_row(row_idx)
        if 0 <= row_idx < self.tbl_invoices.rowCount():
            self.tbl_invoices.selectRow(row_idx)

    def _on_pause(self) -> None:
        if not self.worker:
            return
        self._paused = not self._paused
        self.worker.toggle_pause(self._paused)
        self.btn_pause.setText("继续" if self._paused else "暂停")
        self._append_log("已暂停任务" if self._paused else "已继续任务")

    def _on_stop(self) -> None:
        if self.worker:
            self.worker.request_stop()
            self._append_log("正在等待当前步骤安全退出...")

    def _on_finished_all(self, results: list[ReleaseResult], docx_path: str) -> None:
        self.btn_start.setEnabled(True)
        self.btn_scan.setEnabled(True)
        self.btn_pause.setEnabled(False)
        self.btn_stop.setEnabled(False)
        msg = f"本批处理完成，共 {len(results)} 张。"
        if docx_path:
            msg += f"\nDOCX 报告已保存至：\n{docx_path}"
        QMessageBox.information(self, "发布任务结束", msg)

    def _on_export_docx(self) -> None:
        if not self.results_map:
            QMessageBox.information(self, "提示", "当前还没有发布结果可导出。")
            return
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        default_path = str(self.cfg.resolved_output_dir() / f"QuickDice-发布报告-{ts}.docx")
        chosen, _ = QFileDialog.getSaveFileName(self, "导出中文 DOCX 发布报告", default_path, "Word 文档 (*.docx)")
        if not chosen:
            return
        out = generate_release_docx_report(list(self.results_map.values()), chosen)
        self._append_log(f"已手动导出 DOCX 报告：{out}")
        QMessageBox.information(self, "导出成功", f"报告已保存：\n{out}")

"""Page composition only. Business handlers remain on the existing MainWindow."""
from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (QCheckBox,
    QPushButton,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLayout,
    QPlainTextEdit,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QToolButton,
    QTreeWidget,
    QVBoxLayout,
    QWidget)

from .components import (AnimatedIconButton,
    ModernComboBox,
    ModernDateInput,
    ModernLineEdit,
    ModernTable,
    PrimaryButton,
    ProgressIndicator,
    SecondaryButton,
    TopNav,
    StatusIndicator,
    ToastNotification)
from .tokens import TOKENS as T
# 「下一步：模型」按钮要用 Page；原来只在 _build 里局部 import，按钮 lambda 里取不到 → NameError（A8）
from .navigation import Page
from ..paths import DATA_DIR
from ..domain import Period
from ..errors import ErrorCode, ERROR_LABELS
from ..excel import HEADERS


def text(value: str, role: str = "", wrap: bool = True) -> QLabel:
    control = QLabel(value)
    control.setWordWrap(wrap)
    control.setTextFormat(Qt.TextFormat.PlainText)
    control.setMinimumWidth(0)
    if role:
        control.setObjectName(role)
    return control


def action(title: str, callback, primary=False, name=""):
    control = (PrimaryButton if primary else SecondaryButton)(title, icon_name=name)
    control.clicked.connect(callback)
    return control


def surface(title: str = ""):
    frame = QFrame()
    frame.setObjectName("surface")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(T.space_lg, T.space_md, T.space_lg, T.space_md)
    layout.setSpacing(T.space_md)
    if title:
        layout.addWidget(text(title, "sectionTitle"))
    return frame, layout


def feedback(value: str, tone="info"):
    control = text(value, "inlineFeedback")
    control.setProperty("tone", tone)
    return control


class _RulesTabsShim:
    """兼容层：规则模板页已拆成「申报参数卡 + 编码抽屉」。

    旧代码/测试用 rules_tabs.setCurrentIndex(2) 表示「发票编码」，
    这里转换成打开抽屉，其余索引视为申报参数。
    """

    def __init__(self, window):
        self._window = window

    def setCurrentIndex(self, index: int) -> None:
        if int(index) == 2:
            self._window._open_stock_drawer()

    def currentIndex(self) -> int:
        drawer = getattr(self._window, "stock_drawer", None)
        return 2 if drawer is not None and drawer.isVisible() else 0

    def count(self) -> int:
        return 3


class FixedPage(QWidget):
    """Workbench owns its table scrolling; never scroll the whole PDF workspace."""
    def __init__(self,page):
        super().__init__();layout=QVBoxLayout(self);layout.setContentsMargins(0,0,0,0);layout.addWidget(page)
    def viewport(self):return self


class ModernPagesMixin:
    def _build(self):
        shell = QWidget()
        from .. import __version__
        from .navigation import TITLES, Page
        shell_layout = QVBoxLayout(shell)
        shell_layout.setContentsMargins(0, 0, 0, 0)
        shell_layout.setSpacing(0)
        self.header = QWidget()
        self.header.setObjectName("appHeader")
        self.header.setFixedHeight(52)
        head = QHBoxLayout(self.header)
        head.setContentsMargins(14, 0, 14, 0)
        head.setSpacing(10)
        logo = QWidget()
        logo.setObjectName("brandLogo")
        logo.setFixedSize(16, 16)
        self.brand_label = text("QuickDice 录票助手", "brand", False)
        self.brand_sub = text(f"v{__version__}", "brandSub", False)
        head.addWidget(logo)
        head.addWidget(self.brand_label)
        head.addWidget(self.brand_sub)
        head.addSpacing(14)
        self.nav = TopNav(list(TITLES))
        head.addWidget(self.nav, 1)
        self.header_status = QWidget()
        self.header_status.setObjectName("headerStatus")
        # nav 用了 stretch=1 会吃掉全部剩余宽度，把这块挤成 0 宽——账套标签、
        # 刷新/重启按钮就全看不见了（2026-11-20 截图：顶栏右侧整片空白）。
        # 给个最小宽度保证它一定占位。
        self.header_status.setMinimumWidth(430)
        status_row = QHBoxLayout(self.header_status)
        status_row.setContentsMargins(0, 0, 0, 0)
        status_row.setSpacing(6)
        self.account_dot = QWidget()
        self.account_dot.setObjectName("accountDot")
        self.account_dot.setFixedSize(6, 6)
        self.account_label = text("未连接账套", "muted", False)
        status_row.addWidget(self.account_dot)
        status_row.addWidget(self.account_label)
        self.queue_state_label = text("", "muted", False)
        self.queue_state_label.hide()
        status_row.addWidget(self.queue_state_label)
        self.lock_hint = text("运行中，配置已锁定", "muted", False)
        self.lock_hint.setStyleSheet(f"color:{__import__('quickdice.ui.tokens', fromlist=['TOKENS']).TOKENS.warning};")
        self.lock_hint.hide()
        status_row.addWidget(self.lock_hint)
        self.erp_version_label = text("", "muted", False)
        self.erp_version_label.hide()
        status_row.addWidget(self.erp_version_label)
        # 开发与验证用的两个入口，固定在账套状态最右侧：
        #   刷新应用 —— 只重载数据与状态，不动进程，改配置后用
        #   重启应用 —— 起新实例接管后本实例退出，改完代码后用
        status_row.addSpacing(8)
        self.refresh_app_btn = SecondaryButton("刷新应用")
        self.refresh_app_btn.setToolTip("重新加载数据与状态，不重启进程")
        self.refresh_app_btn.clicked.connect(lambda: self._refresh_app())
        self.refresh_app_btn.hide()  # 已收起，按 Esc 或用页内「刷新清单」即可刷新
        self.restart_app_btn = SecondaryButton("重启应用")
        self.restart_app_btn.setToolTip("重启并加载最新代码，用于验证修改是否生效")
        self.restart_app_btn.clicked.connect(lambda: self._restart_app())
        status_row.addWidget(self.restart_app_btn)
        head.addWidget(self.header_status)
        shell_layout.addWidget(self.header)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        content = QWidget()
        content.setObjectName("workspace")
        self.workspace_layout = QVBoxLayout(content)
        body = self.workspace_layout
        body.setContentsMargins(14, 10, 14, 8)
        body.setSpacing(8)
        top = QHBoxLayout()
        top.setSpacing(8)
        self.company_caption = text("当前公司", "muted", False)
        self.company_caption.hide()
        self.company_box = ModernComboBox()
        self.company_box.setEditable(True)
        self.company_box.setMinimumWidth(160)
        self.company_box.setInsertPolicy(ModernComboBox.InsertPolicy.NoInsert)
        self.company_box.lineEdit().setPlaceholderText("输入或选择公司名称，回车切换；输入新名称回车即新建")
        # 边打边过滤：输入几个字母就能找到历史公司
        completer = self.company_box.completer()
        if completer is not None:
            completer.setFilterMode(Qt.MatchFlag.MatchContains)
            completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
            completer.setCompletionMode(completer.CompletionMode.PopupCompletion)
        self.company_box.setAccessibleName("当前公司，可直接输入")
        self.company_box.activated.connect(self._activate_company)
        from .workflow_components import CompanySaveButton
        self.company_save = CompanySaveButton()
        self.company_save.clicked.connect(self._activate_company)
        self.mode_badge = StatusIndicator("ERP 写入禁用", "primary")
        self.mode_badge.setToolTip("支持本地 OCR 和 Dry Run；云端视觉默认关闭，须单独授权；ERP 写入禁用")
        self.mode_badge.hide()
        from .workflow_components import CompanyTag
        # 公司切换器收进顶栏右侧，作为账套标签；中间那条大空白按钮取消
        self.company_tag = CompanyTag(self)
        self.company_tag.setObjectName("companyChip")
        self.company_tag.setMaximumWidth(180)
        head.addWidget(self.company_tag)
        # 用户 2026-11-20 要求：顶栏已有账套标签，这里重复显示公司名冗余。
        # 只 hide() 不够——QStackedWidget 切页时会重新 show 子控件，必须从布局摘掉。
        # 只摘出布局、不 setParent(None)：workflow_controller 还会对
        # company_tag 调 setVisible/update_name，脱离父级会变成浮动窗口。
        head.removeWidget(self.company_tag)
        self.company_tag.hide()
        self.scan_button = action("扫描 PDF", self._scan, name="folder")
        self.run_button = action("开始 Dry Run", self._run, True, "play")
        self.stop_button = AnimatedIconButton("pause", "暂停模拟，在当前任务结束后生效")
        self.stop_button.clicked.connect(self._stop)
        self.stop_button.setEnabled(False)
        # Simulation commands are moved to the dashboard's advanced drawer.
        self.pages = QStackedWidget()
        self.page_widgets = []
        from .invoice_review import InvoiceReview
        self.invoice_review=InvoiceReview(self)
        for title, description, builder in [
            ("配置", "公司与目录、申报参数、发票编码", self._config_page),
            ("模型", "选择平台，验证并应用适合的模型", self._model_center),
            ("ERP 录入", "识别开票 → 逐票驱动 ERP，实时看日志", self._erp_entry_page),
            ("异常", "先处理业务问题，再按需查看技术记录", self._records),
        ]:
            page = QWidget()
            page.setObjectName("page")
            layout = QVBoxLayout(page)
            layout.setContentsMargins(0, 8, 4, 10)
            layout.setSpacing(12)
            heading = QVBoxLayout()
            heading.setContentsMargins(2, 0, 2, 0)
            heading.setSpacing(3)
            heading.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            title_label = text(title, "pageTitle", False)
            title_label.setFixedHeight(28)
            heading.addWidget(title_label)
            subtitle = text(description, "subtitle", False)
            subtitle.setMaximumWidth(760)
            subtitle.setFixedHeight(16)
            heading.addWidget(subtitle)
            page.setProperty("subtitle_control",subtitle)
            heading_widget=QWidget()
            heading_widget.setObjectName("pageHeading")
            heading_widget.setLayout(heading)
            heading_widget.setFixedHeight(54)
            page.setProperty('heading_control',heading_widget)
            layout.addWidget(heading_widget)
            builder(layout)
            layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
            if title=='ERP 录入':
                # 表格与日志各自滚动，整页不要再套滚动条
                layout.setSizeConstraint(QLayout.SizeConstraint.SetDefaultConstraint)
                # 顶栏 tab 已经写明"ERP 录入"，页内再放一遍大标题是重复。
                # hide() 会被切页时的 show 覆盖，所以直接摘掉并压成 0 高。
                layout.removeWidget(heading_widget)
                heading_widget.setParent(None)
                heading_widget.setFixedHeight(0)
                heading_widget.hide()
                # setParent(None) 后只剩局部变量引用它，出了循环就被释放；
                # 页面属性里还存着它的指针，resizeEvent 一访问就 access violation（A3）。
                # 属性清掉、控件交给 Qt 删除，不再留悬空指针。
                page.setProperty('heading_control', None)
                heading_widget.deleteLater()
                scroll = FixedPage(page)
            else:
                scroll = QScrollArea();scroll.setWidgetResizable(True)
                scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff);scroll.setWidget(page)
            self.pages.addWidget(scroll)
            self.page_widgets.append(page)
        self.nav.currentRowChanged.connect(self.pages.setCurrentIndex)
        self.nav.currentRowChanged.connect(self._page_changed)
        self.nav.setCurrentRow(0)
        body.addWidget(self.pages, 1)
        row.addWidget(content, 1)
        shell_layout.addLayout(row, 1)
        self.setCentralWidget(shell)
        self.toast = ToastNotification(shell)
        # 总控制台的进度/队列控件仍有回调在用（扫描、演示、refresh）。
        # P2 会把它们并入 ERP 页；在那之前先离屏构建，功能不变、界面不占位。
        self._dashboard_host = QWidget()
        self._dashboard_host.hide()
        self._dashboard(QVBoxLayout(self._dashboard_host))
        self.toast = ToastNotification(shell)
        self.statusBar().showMessage("先配置公司与目录，再按流程开始本地识别")

    def _dashboard(self, layout):
        from .workflow_components import WorkflowPrompt
        self.workflow_prompt=WorkflowPrompt(self);layout.addWidget(self.workflow_prompt)
        metrics = QHBoxLayout()
        metrics.setSpacing(12)
        # Retain original KPI indexes for callers/tests; only three core metrics are visible.
        self.kpis = [QLabel("0") for _ in range(5)]  # legacy service counters, never reinterpreted
        self.dashboard_counts={}
        self.metric_frames=[]
        self.metric_notes=[]
        for index,(key,title) in enumerate([('total','发票总数'),('pending','待处理'),('running','处理中'),('review','待人工核对'),('done','已完成')]):
            frame = QFrame()
            frame.setObjectName("metric")
            frame.setFixedHeight(56)
            content = QHBoxLayout(frame)
            content.setContentsMargins(12, 6, 12, 6)
            names = QVBoxLayout()
            names.setSpacing(3)
            names.addWidget(text(title, "metricLabel", False))
            note_label=text('',"muted",False)
            names.addWidget(note_label)
            self.metric_notes.append(note_label)
            content.addLayout(names, 1)
            value=QLabel('0');value.setObjectName('metricValue');self.dashboard_counts[key]=value
            content.addWidget(value)
            metrics.addWidget(frame, 1)
            self.metric_frames.append(frame)
        layout.addLayout(metrics)
        current, current_layout = surface()
        self.current_frame=current
        line = QHBoxLayout()
        line.addWidget(text("当前任务", "sectionTitle", False))
        self.current_task = text("等待扫描", "muted", False)
        self.current_task.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        line.addWidget(self.current_task, 1)
        self.task_progress_label = text("0 / 0", "muted", False)
        line.addWidget(self.task_progress_label)
        self.erp_status = StatusIndicator("ERP 未连接", "neutral")
        self.erp_status.setToolTip("ERP 试点：未连接或探测真实 QuickDice，自动写入始终禁用")
        line.addWidget(self.erp_status)
        current_layout.addLayout(line)
        self.batch_overview = text('', 'muted', False);self.batch_overview.hide();current_layout.addWidget(self.batch_overview)
        self.progress_bar = ProgressIndicator()
        current_layout.addWidget(self.progress_bar)
        commands=QHBoxLayout()
        self.start_local_button=action('开始',self._start_fast_invoices,True,'play')
        self.pause_local_button=action('暂停',self._pause_invoices,name='pause')
        self.resume_local_button=action('继续',self._start_fast_invoices,name='refresh')
        commands.addWidget(self.start_local_button);commands.addWidget(self.pause_local_button);commands.addWidget(self.resume_local_button);self.open_fast_output=action('打开结果目录',self._open_fast_output);commands.addWidget(self.open_fast_output);self.erp_preflight_button=action('ERP 预检',self._erp_preflight);commands.addWidget(self.erp_preflight_button);commands.addStretch()
        current_layout.addLayout(commands)
        layout.addWidget(current)
        toolbar = QHBoxLayout()
        toolbar.addWidget(text("最近发票", "sectionTitle", False))
        self.queue_search = ModernLineEdit()
        self.queue_search.setPlaceholderText("搜索文件名或 Cost Center")
        self.queue_search.setAccessibleName("搜索发票任务")
        toolbar.addWidget(self.queue_search, 1)
        self.queue_filter = ModernComboBox()
        for title, value in [("全部状态", ""), ("待处理", "QUEUED"), ("模拟完成", "SIMULATED"), ("异常待核实", "issues")]:
            self.queue_filter.addItem(title, value)
        toolbar.addWidget(self.queue_filter)
        self.demo_button = action("模拟示例", self._demo)
        layout.addLayout(toolbar)
        self.result_label = text("请选择公司和目录，扫描 PDF 后开始模拟。", "muted")
        layout.addWidget(self.result_label)
        self.queue = ModernTable(["PDF 相对路径", "Cost Center 候选", "任务状态", "异常分类", "重试"])
        self.queue.set_empty_text("暂无发票任务\n选择目录后扫描 PDF，或载入模拟示例")
        self.queue.setMinimumHeight(150)
        self.queue.setColumnHidden(3,True);self.queue.setColumnHidden(4,True)
        self.queue.horizontalHeader().setStretchLastSection(False)
        self.queue.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col, width in [(1, 190), (2, 100), (3, 155), (4, 50)]:
            self.queue.setColumnWidth(col, width)
        self.queue.itemSelectionChanged.connect(self._show_task)
        self.queue.itemDoubleClicked.connect(lambda _item:self._toggle_task_detail())
        self.queue_search.textChanged.connect(self._filter_queue)
        self.queue_filter.currentIndexChanged.connect(self._filter_queue)
        self.recent_invoices=ModernTable(['最近发票','当前状态']);self.recent_invoices.set_empty_text('暂无真实发票任务；配置目录后开始识别')
        self.recent_invoices.horizontalHeader().setStretchLastSection(False)
        self.recent_invoices.horizontalHeader().setSectionResizeMode(0,QHeaderView.ResizeMode.Stretch)
        self.recent_invoices.setColumnWidth(1,190)
        self.recent_invoices.itemDoubleClicked.connect(self._open_recent_invoice)
        layout.addWidget(self.recent_invoices,1)
        bottom = QHBoxLayout()
        self.recent_exception = text("最近异常：暂无", "muted")
        bottom.addWidget(self.recent_exception, 1)
        self.detail_button = action("查看任务详情", self._toggle_task_detail)
        bottom.addWidget(self.detail_button)
        layout.addLayout(bottom)
        self.task_detail = QPlainTextEdit()
        self.task_detail.setReadOnly(True)
        self.task_detail.setMinimumHeight(110)
        self.task_detail.setMaximumHeight(180)
        self.task_detail.hide()
        layout.addWidget(self.task_detail)
        self.dashboard_advanced=QCheckBox('高级运行状态与模拟工具')
        layout.addWidget(self.dashboard_advanced)
        advanced=QWidget();advanced_layout=QVBoxLayout(advanced);advanced_layout.setContentsMargins(0,0,0,0)
        extra=QHBoxLayout();advanced_layout.addLayout(extra)
        for control in (self.scan_button,self.run_button,self.stop_button,self.demo_button):extra.addWidget(control)
        extra.addWidget(text('模拟完成不代表真实财务录入完成','muted'))
        filters=QHBoxLayout();filters.addWidget(self.queue_search,1);filters.addWidget(self.queue_filter);advanced_layout.addLayout(filters);advanced_layout.addWidget(self.queue)
        advanced.hide();self.dashboard_advanced.toggled.connect(advanced.setVisible);layout.addWidget(advanced)
        self.erp_status.hide();self.detail_button.hide();self.recent_exception.hide()
        self.result_label.setText('开始执行本地识别；全部候选仍需人工核对，ERP 写入保持禁用。')
        self.dashboard_advanced.toggled.connect(self.detail_button.setVisible)
        self.dashboard_advanced.toggled.connect(self.recent_exception.setVisible)
        self.result_label.hide();self.dashboard_advanced.toggled.connect(self.result_label.setVisible)

    def _stock(self, layout):
        toolbar = QHBoxLayout()
        self.stock_search = ModernLineEdit()
        self.stock_search.setPlaceholderText("搜索 Stock Group")
        self.stock_search.setMaximumWidth(310)
        self.stock_search.setAccessibleName("搜索 Stock Group")
        self.stock_search.setParent(self);self.stock_search.hide()
        toolbar.addStretch()
        self.stock_summary = text("8 个默认分组", "muted", False)
        toolbar.addWidget(self.stock_summary)
        layout.addLayout(toolbar)
        self.stock_actions = QHBoxLayout()
        self.save_stock_button = action("保存规则", self._save_stock, True, "save")
        self.stock_actions.addWidget(self.save_stock_button)
        self.stock_actions.addStretch()
        self.new_group = ModernLineEdit()
        self.new_group.setPlaceholderText("输入分组名称")
        self.new_group.setMinimumWidth(120)
        self.new_group.setMaximumWidth(280)
        self.new_group.setAccessibleName("新增 Stock Group 名称")
        self.new_group.returnPressed.connect(self._add_group)
        self.stock_actions.addWidget(self.new_group, 1)
        self.add_group_button = action("新增分组", self._add_group, name="plus")
        self.stock_actions.addWidget(self.add_group_button)
        layout.addLayout(self.stock_actions)
        layout.addWidget(feedback("票面 Code 优先。确认无票面 Code 时：禁用组按替代规则生成；启用组不生成。起点可编辑，先预览校验再保存未来版本；历史编号不变。"))
        self.stock_table = ModernTable(["Stock Group", "启用原分组", "替代 Stock Group", "GSCode 起始编号", "操作"])
        self.stock_table.setMinimumHeight(260)
        self.stock_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col, width in [(1, 110), (2, 150), (3, 125), (4, 115)]:
            self.stock_table.setColumnWidth(col, width)
        self.stock_table.horizontalHeader().setStretchLastSection(False)
        self.stock_table.setColumnWidth(5, 85)
        self.stock_table.set_empty_text("请先选择公司，再配置 Stock Group")
        self.stock_search.textChanged.connect(lambda value: self.stock_table.filter_text(value, [0]))
        layout.addWidget(self.stock_table, 1)
        layout.addWidget(text("所有分组均可确认后归档移除；先处理替代关联。历史编号保留，同名恢复不重置序列。编号空间：DRY_RUN", "muted"))

    def _path_card(self, key, title, hint):
        """一个目录字段卡：标题+状态、输入框+浏览，两列并排放（已移除复制按钮）。"""
        panel, content = surface()
        content.setContentsMargins(10, 8, 10, 8)
        content.setSpacing(4)
        head = QHBoxLayout()
        label = text(title, "sectionTitle", False)
        label.setToolTip(hint)
        head.addWidget(label)
        head.addStretch()
        state = StatusIndicator("未选择")
        self.path_status[key] = state
        head.addWidget(state)
        content.addLayout(head)
        row = QHBoxLayout()
        row.setSpacing(6)
        entry = ModernLineEdit()
        entry.setAccessibleName(title)
        entry.setPlaceholderText("选择本地目录…")
        entry.editingFinished.connect(self._persist_paths)
        self.path_inputs[key] = entry
        row.addWidget(entry, 1)
        row.addWidget(action("浏览…", lambda checked=False, k=key: self._browse_directory(k)))
        content.addLayout(row)
        return panel

    def _folders(self, layout):
        # ① 公司（新建 / 复制配置 / 删除合并进下拉菜单「管理 ▾」）
        from PySide6.QtWidgets import QMenu
        panel, content = surface("当前公司")
        content.setContentsMargins(10, 8, 10, 8)
        content.setSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.company_arrow = QToolButton()
        self.company_arrow.setText("▾")
        self.company_arrow.setToolTip("展开公司列表")
        self.company_arrow.setCursor(Qt.CursorShape.PointingHandCursor)
        self.company_arrow.setStyleSheet(
            "QToolButton{border:none;background:transparent;color:#5A6B82;font-size:14px;padding:0 4px;}")
        self.company_arrow.clicked.connect(self.company_box.showPopup)
        holder = QWidget()
        holder_row = QHBoxLayout(holder)
        holder_row.setContentsMargins(0, 0, 0, 0)
        holder_row.setSpacing(0)
        holder_row.addWidget(self.company_box, 1)
        holder_row.addWidget(self.company_arrow)
        row.addWidget(holder, 1)
        self.company_save.setToolTip("保存并加载当前公司配置")
        row.addWidget(self.company_save)
        # 本公司 VAT：以前写死在代码里，客户没处填（2026-12-03）。没选公司时不能填
        self.company_vat_input = ModernLineEdit()
        self.company_vat_input.setPlaceholderText("本公司 VAT（15 位）")
        self.company_vat_input.setToolTip("用来分清发票上的买方和卖方，避免把本公司当成供应商")
        self.company_vat_input.setAccessibleName("本公司 VAT")
        self.company_vat_input.setFixedWidth(180)
        self.company_vat_input.setEnabled(False)
        self.company_vat_input.editingFinished.connect(self._persist_company_vat)
        row.addWidget(self.company_vat_input)

        # 合并「新建 / 复制配置 / 删除」到下拉按钮
        self.company_actions_btn = QToolButton()
        self.company_actions_btn.setText("管理 ▾")
        self.company_actions_btn.setProperty("menuBtn", True)
        self.company_actions_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.company_actions_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        company_menu = QMenu(self.company_actions_btn)
        company_menu.addAction("新建公司", self._new_company)
        company_menu.addAction("复制当前配置", self._copy_company_config)
        company_menu.addSeparator()
        company_menu.addAction("删除当前公司", self._delete_company)
        self.company_actions_btn.setMenu(company_menu)
        row.addWidget(self.company_actions_btn)

        # 保留隐藏引用，兼容外部代码
        self.new_company_button = action("新建", self._new_company)
        self.copy_company_button = action("复制配置", self._copy_company_config)
        self.delete_company_button = action("删除", self._delete_company)
        for btn in (self.new_company_button, self.copy_company_button, self.delete_company_button):
            btn.hide()
        content.addLayout(row)
        layout.addWidget(panel)

        # ②③ 四个目录两两并排
        self.path_inputs = {}
        self.path_status = {}
        self.copy_buttons = {}
        pairs = QGridLayout()
        pairs.setHorizontalSpacing(8)
        pairs.setVerticalSpacing(8)
        pairs.addWidget(self._path_card("invoice_root", "待录发票", "递归扫描所有 PDF"), 0, 0)
        pairs.addWidget(self._template_card(), 0, 1)
        pairs.addWidget(self._path_card("reference_root", "参考资料", "供应商 / 购买账户 / 成本中心台账"), 1, 0)
        pairs.addWidget(self._path_card("output_root", "分析结果", "按公司与批次保留相对路径，禁止与资料目录重叠"), 1, 1)
        layout.addLayout(pairs)

        # 客户版不解释实现细节：反馈只在出错时出现
        self.folder_feedback = feedback("")
        self.folder_feedback.hide()
        layout.addWidget(self.folder_feedback)
        self.mirror_hint = feedback("")
        self.mirror_hint.hide()
        layout.addWidget(self.mirror_hint)

    def _config_page(self, layout):
        """配置页：公司 → 四目录 → 申报参数 → 发票编码 → 目录预览。"""
        self._folders(layout)
        panel, content = surface("申报参数")
        content.setContentsMargins(10, 8, 10, 8)
        content.setSpacing(6)
        self._date_rules(content)
        layout.addWidget(panel)
        self._config_tail(layout)

    def _config_tail(self, layout):
        """编码入口 + 三个目录预览 + 下一步。"""
        # ⑤ 发票编码单行
        panel, content = surface()
        row = QHBoxLayout()
        row.addWidget(text("发票编码", "sectionTitle", False))
        self.stock_summary = text("8 个默认分组", "muted", False)
        row.addWidget(self.stock_summary)
        row.addStretch()
        row.addWidget(action("编辑规则", self._open_stock_drawer, True))
        content.addLayout(row)
        layout.addWidget(panel)
        # 抽屉在启动时就建好（隐藏），_populate_stock 等逻辑依赖其中的控件
        from .drawers import StockDrawer
        self.stock_drawer = StockDrawer(self)
        self.stock_drawer.hide()
        self.rules_tabs = _RulesTabsShim(self)

        # 目录预览（只读）
        self.reference_summary = text("", "muted")
        self.reference_summary.setParent(self)
        self.reference_summary.hide()
        self.reference_detail = QPlainTextEdit()
        self.reference_detail.setReadOnly(True)
        self.reference_detail.setMinimumHeight(85)
        self.reference_detail.setMaximumHeight(110)
        self.reference_detail.setParent(self)
        self.reference_detail.hide()
        self.folder_tree = QTreeWidget()
        self.folder_tree.setHeaderLabels(["文件或目录", "Cost Center 候选", "任务状态"])
        self.folder_tree.setColumnWidth(0, 400)
        self.folder_tree.setColumnWidth(1, 230)
        self.folder_tree.setMinimumHeight(180)
        self.folder_tree.setAlternatingRowColors(True)
        self.folder_tree.setAccessibleName("发票相对目录树")
        self.folder_tree.setParent(self)
        self.folder_tree.hide()
        row = QHBoxLayout()
        self.directory_trees = {}
        self.directory_empty = {}
        self.directory_state = {}
        for key, title in [("invoice_root", "待录发票"), ("reference_root", "参考资料"), ("output_root", "分析结果")]:
            panel, content = surface(title)
            content.setContentsMargins(10, 8, 10, 8)
            content.setSpacing(6)
            header_title = content.itemAt(0).widget()
            content.removeWidget(header_title)
            header = QHBoxLayout()
            header.setSpacing(8)
            header.addWidget(header_title, 0, Qt.AlignmentFlag.AlignVCenter)
            state_line = text("未选择目录", "muted", False)
            self.directory_state[key] = state_line
            header.addWidget(state_line, 0, Qt.AlignmentFlag.AlignVCenter)
            header.addStretch(1)
            if key == "invoice_root":
                # 用户 2026-11-25：标题右侧放「颠倒顺序」按钮；录票按这个列表从上到下的顺序录（凭证号连续）
                self.invoice_order_btn = QPushButton("颠倒顺序")
                self.invoice_order_btn.setAccessibleName("颠倒待录发票顺序")
                self.invoice_order_btn.setToolTip("录票按此列表从上到下的顺序进行；点一下把顺序上下颠倒")
                self.invoice_order_btn.clicked.connect(self._toggle_invoice_order)
                header.addWidget(self.invoice_order_btn, 0, Qt.AlignmentFlag.AlignVCenter)
            content.insertLayout(0, header)
            from PySide6.QtWidgets import QTreeView
            tree = QTreeView()
            tree.setMinimumHeight(120)
            tree.setMinimumWidth(0)
            tree.setAlternatingRowColors(True)
            empty = text("请选择目录后查看文件", "muted")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setMinimumHeight(120)
            content.addWidget(empty, 1)
            self.directory_empty[key] = empty
            tree.hide()
            content.addWidget(tree, 1)
            self.directory_trees[key] = tree
            row.addWidget(panel, 1)
        layout.addLayout(row, 1)

    def _toggle_invoice_order(self):
        self.entry_order_desc = not bool(getattr(self, "entry_order_desc", False))
        self._apply_invoice_order()
        self._save_config()

    def _apply_invoice_order(self):
        """待录发票目录树按名称排序：升序（A→Z）或降序。录票顺序与这里从上到下一致。"""
        desc = bool(getattr(self, "entry_order_desc", False))
        btn = getattr(self, "invoice_order_btn", None)
        if btn is not None:
            btn.setText("颠倒顺序（当前 Z→A）" if desc else "颠倒顺序（当前 A→Z）")
        tree = getattr(self, "directory_trees", {}).get("invoice_root")
        model = tree.model() if tree is not None else None
        if model is not None:
            order = Qt.SortOrder.DescendingOrder if desc else Qt.SortOrder.AscendingOrder
            model.sort(0, order)

    def _template_card(self):
        """Excel 模板卡：与「待录发票」并排。"""
        panel, content = surface()
        content.setContentsMargins(12, 10, 12, 10)
        content.setSpacing(6)
        head = QHBoxLayout()
        head.addWidget(text("Excel 模板", "sectionTitle", False))
        head.addStretch()
        self.template_verify_state = StatusIndicator("未校验")
        head.addWidget(self.template_verify_state)
        content.addLayout(head)
        row = QHBoxLayout()
        self.template_input = ModernLineEdit()
        self.template_input.setPlaceholderText("留空使用内置 A–Q 契约")
        self.template_input.setAccessibleName("Excel 模板路径")
        row.addWidget(self.template_input, 1)
        row.addWidget(action("浏览…", self._browse_template))
        row.addWidget(action("校验", self._validate_template))
        content.addLayout(row)
        self.template_status = feedback("仅使用第一张表 A–Q 标题，不导入演示行、备注行或历史商品。")
        self.template_status.hide()      # 客户版不展示实现细节，校验失败时再显示
        content.addWidget(self.template_status)
        return panel

    def _persist_company_vat(self):
        if self.company_id is None or getattr(self, "_loading", False):
            return
        vat = self.company_vat_input.text().strip()
        if vat == self.store.config(self.company_id).company_vat:
            return
        from ..erp.entrydata import vat_format_issue
        if vat_format_issue(vat):
            self.toast.notify("本公司 VAT 应为 15 位数字、首尾都是 3，请核对")
        self._save_config(silent=True)

    def _persist_dates(self):
        """年月输完即校验保存，不必再点保存按钮。"""
        if getattr(self, "company_id", None) is None:
            return
        try:
            self._save_config(silent=True)
        except Exception:
            pass

    def _open_stock_drawer(self):
        from .drawers import StockDrawer
        if not hasattr(self, "stock_drawer"):
            self.stock_drawer = StockDrawer(self)
        self.stock_drawer.show_at(self)

    def _new_company(self):
        """新建公司：清空名称后由用户输入，回车创建。"""
        self.company_box.setEditText("")
        self.company_box.setFocus()
        self.toast.notify("输入新公司名称后点「保存公司」创建")

    def _delete_company(self):
        """删除当前公司（含配置与编码规则）。有发票任务时拒绝，避免孤儿数据。"""
        if self.company_id is None:
            self._error("请先选择要删除的公司")
            return
        if getattr(self, "thread", None) is not None:
            self._error("任务运行中，结束后再删除公司")
            return
        name = self.company_box.currentText().strip()
        from PySide6.QtWidgets import QMessageBox
        answer = QMessageBox.question(
            self, "删除公司",
            f"确定删除「{name}」及其配置、编码规则吗？\n此操作不可撤销。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.store.delete_company(self.company_id)
            self.company_id = None
            self.company_vat_input.clear()
            self.company_vat_input.setEnabled(False)
            self._load_company_history()
            self.company_box.setCurrentIndex(-1)
            self.company_box.setEditText("")
            self.toast.notify(f"已删除「{name}」")
        except Exception as exc:
            self._error(str(exc))

    def _copy_company_config(self):
        """复制当前公司的全部配置到一个新公司名下。"""
        base = self.company_box.currentText().strip()
        if not base or self.company_id is None:
            self._error("请先选择要复制的公司")
            return
        name = f"{base} 副本"
        suffix = 2
        existing = {c["name"].casefold() for c in self.store.companies()}
        while name.casefold() in existing:
            name = f"{base} 副本{suffix}"
            suffix += 1
        try:
            config = self._current_config()
            config.company_vat = ""  # 另一家公司的 VAT 不能照抄
            target_id = self.store.company(name)
            self.store.save_config(target_id, config)
            self.company_box.setEditText(name)
            self._activate_company()
            self.toast.notify(f"已复制配置到「{name}」")
        except Exception as exc:
            self._error(str(exc))

    def _model_center(self,layout):
        from .model_center import ModelCenter
        self.model_center=ModelCenter(self.invoice_review);layout.addWidget(self.model_center,1)

    def _records(self, layout):
        """异常页：左边待处理问题，右边采集台，一屏两栏。"""
        from PySide6.QtWidgets import QSplitter
        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)

        left = QWidget()
        l = QVBoxLayout(left)
        l.setContentsMargins(0, 0, 0, 0)
        l.setSpacing(6)
        l.addWidget(text("待处理问题", "sectionTitle", False))
        self.business_issues = ModernTable(["发票", "需要处理的问题", "状态"])
        self.business_issues.setMinimumHeight(180)
        self.business_issues.setWordWrap(True)
        header = self.business_issues.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.business_issues.setColumnWidth(0, 200)
        self.business_issues.setColumnWidth(2, 130)
        self.business_issues.itemDoubleClicked.connect(self._open_business_issue)
        l.addWidget(self.business_issues, 1)
        l.addWidget(feedback("单票失败只记一笔，不阻塞队列；只有保存结果不明（SAVE_UNCLEAR）才停整条队列。"
                             "已成功的票不会重复录入。"))
        split.addWidget(left)

        right = QWidget()
        c = QVBoxLayout(right)
        c.setContentsMargins(0, 0, 0, 0)
        c.setSpacing(6)
        line = QHBoxLayout()
        line.addWidget(text("录票采集器", "sectionTitle", False))
        self.collect_state = StatusIndicator("未开始")
        line.addWidget(self.collect_state)
        line.addStretch()
        self.collect_start = action("开始采集", self._start_collect, True, "play")
        self.collect_stop = action("停止", self._stop_collect)
        self.collect_stop.setEnabled(False)
        line.addWidget(self.collect_start)
        line.addWidget(self.collect_stop)
        c.addLayout(line)
        c.addWidget(feedback("在 ERP 里正常手工录一张票即可；只记录窗口切换与点击坐标，不拦截输入、不截图。"))
        self.collect_log = QPlainTextEdit()
        self.collect_log.setReadOnly(True)
        self.collect_log.setMaximumBlockCount(3000)
        self.collect_log.setPlaceholderText("采集输出会显示在这里…")
        self.collect_log.setStyleSheet(
            "QPlainTextEdit{background:#221F1A;color:#E8E2D4;border-radius:8px;"
            "font-family:'Cascadia Mono',Consolas,monospace;font-size:12px;padding:8px;}")
        self.collect_log.setMinimumHeight(240)
        c.addWidget(self.collect_log, 1)
        c.addWidget(text(f"数据存放在 {DATA_DIR / 'timeline-manual.jsonl'}", "muted"))
        split.addWidget(right)

        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        split.setSizes([700, 500])
        layout.addWidget(split, 1)

        # 旧的高级详情/技术日志控件仍需存在（其它模块会写入），但不再展示
        holder = QWidget()
        h = QVBoxLayout(holder)
        self._errors(h)
        self._logs(h)
        holder.hide()
        holder.setParent(self)
        self.technical_holder = holder

    # ---------- 采集器 ----------
    def _start_collect(self):
        from PySide6.QtCore import QProcess
        import os
        import sys
        if getattr(self, "collect_proc", None) is not None:
            return
        from ..scanner import PROJECT_ROOT
        # 直接跑采集器本体：cmd 包装里的中文 echo 在 UTF-8 代码页下会报错
        script = PROJECT_ROOT / "scripts" / "watch_erp.py"
        if not script.is_file():
            self.collect_log.appendPlainText(f"[错误] 找不到 {script}")
            return
        proc = QProcess(self)
        proc.setWorkingDirectory(str(PROJECT_ROOT))
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        proc.readyReadStandardOutput.connect(self._read_collect)
        proc.finished.connect(self._collect_finished)
        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        from PySide6.QtCore import QProcessEnvironment
        qenv = QProcessEnvironment.systemEnvironment()
        for key, value in env.items():
            qenv.insert(key, value)
        proc.setProcessEnvironment(qenv)
        proc.start(sys.executable, ["-u", str(script)])
        self.collect_proc = proc
        self.collect_state.set_status("采集进行中", "success")
        self.collect_start.setEnabled(False)
        self.collect_stop.setEnabled(True)
        self.collect_log.appendPlainText("[开始] 切到 ERP 正常录票即可，本页可最小化。")

    def _read_collect(self):
        proc = getattr(self, "collect_proc", None)
        if proc is None:
            return
        data = bytes(proc.readAllStandardOutput()).decode("utf-8", "replace")
        if data:
            self.collect_log.appendPlainText(data.rstrip())

    def _collect_finished(self):
        proc = getattr(self, "collect_proc", None)
        if proc is not None:
            proc.deleteLater()
        self.collect_proc = None
        self.collect_state.set_status("已停止", "neutral")
        self.collect_start.setEnabled(True)
        self.collect_stop.setEnabled(False)
        self.collect_log.appendPlainText("[结束] 采集已停止。")

    def _stop_collect(self):
        proc = getattr(self, "collect_proc", None)
        if proc is None:
            return
        pid = int(proc.processId())
        if pid:
            import subprocess
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                           capture_output=True, creationflags=0x08000000)
        proc.kill()
        self._collect_finished()

    def _business_rules(self,layout):
        from .patch_controls import BorderedTabs
        self.rules_tabs=BorderedTabs();self.rule_pages=[]
        self.rules_tabs.setStyleSheet('QTabWidget::tab-bar { alignment:center; }')
        for title,builder in [('日期规则',self._date_rules),('Excel 模板',self._excel),('发票编码',self._stock)]:
            widget=QWidget();inner=QVBoxLayout(widget);builder(inner)
            scroll=QScrollArea();scroll.setWidgetResizable(True);scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff);scroll.setWidget(widget)
            self.rules_tabs.addTab(scroll,title);self.rule_pages.append(widget)
        layout.addWidget(self.rules_tabs,1)
        next_row=QHBoxLayout();next_row.addStretch()
        erp_probe=SecondaryButton('ERP 控件检测');erp_probe.clicked.connect(self._open_erp_pilot);erp_probe.hide()
        next_row.addWidget(action('下一步：模型',lambda:self.nav.setCurrentRow(Page.MODEL)));layout.addLayout(next_row)

    def _erp_entry_page(self, layout):
        from .erp_entry_page import ErpEntryPage
        self.erp_entry = ErpEntryPage(self)
        layout.addWidget(self.erp_entry)

    def _date_rules(self, layout):
        """申报参数：左半边三等宽框（周期/年/月，与上方参考资料卡齐平），右半边两项勾选 + 保存。"""
        from PySide6.QtGui import QIntValidator

        from .components import PeriodComboBox
        self.period = PeriodComboBox()   # 1~12 个月，不再显示「月报 / 季报」（用户 2026-12-05）
        self.period.setMinimumWidth(0)

        self.target_year = ModernLineEdit()
        self.target_year.setPlaceholderText("2026")
        self.target_year.setValidator(QIntValidator(2000, 2100, self))
        self.target_year.setMinimumWidth(0)
        self.target_year.setAccessibleName("目标年份")

        from .components import MonthComboBox
        self.target_month_input = MonthComboBox()   # 01~12 下拉，不再手打（用户 2026-12-05）
        self.target_month_input.setMinimumWidth(0)
        self.target_month_input.setAccessibleName("目标月份")
        self.target_month_input.editingFinished.connect(self._persist_dates)

        # 两列 50% / 50% 网格，与上方「待录发票 / Excel 模板」「参考资料 / 分析结果」精确对齐
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)

        # 左半边：申报周期 / 目标年份 / 目标月份 三个等宽框
        left_row = QHBoxLayout()
        left_row.setContentsMargins(0, 0, 0, 0)
        left_row.setSpacing(8)

        col_period = QVBoxLayout()
        col_period.setSpacing(4)
        col_period.addWidget(text("申报周期", "muted", False))
        col_period.addWidget(self.period)

        col_year = QVBoxLayout()
        col_year.setSpacing(4)
        col_year.addWidget(text("目标年份", "muted", False))
        year_wrap = QHBoxLayout()
        year_wrap.setSpacing(4)
        year_wrap.addWidget(self.target_year, 1)
        year_wrap.addWidget(text("年", "muted", False))
        col_year.addLayout(year_wrap)

        col_month = QVBoxLayout()
        col_month.setSpacing(4)
        col_month.addWidget(text("目标月份", "muted", False))
        month_wrap = QHBoxLayout()
        month_wrap.setSpacing(4)
        month_wrap.addWidget(self.target_month_input, 1)
        month_wrap.addWidget(text("月", "muted", False))
        col_month.addLayout(month_wrap)

        left_row.addLayout(col_period, 1)
        left_row.addLayout(col_year, 1)
        left_row.addLayout(col_month, 1)

        left_box = QWidget()
        left_box.setLayout(left_row)
        grid.addWidget(left_box, 0, 0, Qt.AlignmentFlag.AlignVCenter)

        # 右半边：两个勾选框水平并排整齐对齐 + 最右侧保存按钮（完整说明在悬停提示里，小屏不撑宽）
        self.auto_authorize = QCheckBox("允许自动识别")
        self.auto_authorize.setToolTip("允许自动识别：不再每批弹出「是否授权本批次」，模型费用按实际产生")
        self.auto_authorize.setAccessibleName("允许自动识别")
        self.auto_authorize.toggled.connect(lambda *_: self._save_config())

        self.use_cost_center = QCheckBox("选择 Cost Center")
        self.use_cost_center.setToolTip("录票时选择 Cost Center Account（成本中心按发票所在文件夹匹配；取消勾选则录票时跳过这一步）")
        self.use_cost_center.setAccessibleName("录票时选择成本中心")
        self.use_cost_center.setChecked(True)
        self.use_cost_center.toggled.connect(lambda *_: self._save_config())

        right_row = QHBoxLayout()
        right_row.setContentsMargins(0, 0, 0, 0)
        right_row.setSpacing(14)
        right_row.addWidget(self.auto_authorize, 0, Qt.AlignmentFlag.AlignBottom)
        right_row.addWidget(self.use_cost_center, 0, Qt.AlignmentFlag.AlignBottom)
        right_row.addStretch(1)
        self.save_dates_button = action("保存", self._save_config, True, "save")
        right_row.addWidget(self.save_dates_button, 0, Qt.AlignmentFlag.AlignBottom)

        right_box = QWidget()
        right_box.setLayout(right_row)
        grid.addWidget(right_box, 0, 1, Qt.AlignmentFlag.AlignBottom)

        layout.addLayout(grid)

        # 以下控件不再展示，但 Dry Run 与日期预览仍引用它们，保留为隐藏对象
        self.original_date = ModernDateInput(QDate(2026, 9, 15))
        self.original_date.setDisplayFormat("yyyy-MM-dd")
        self.original_date.hide()
        self.simulated_group = ModernComboBox()
        self.simulated_group.hide()
        self.date_summary = text("", "muted", False)
        self.date_summary.hide()
        self.date_preview = ModernTable(["QuickDice 字段", "原始日期", "处理后日期", "处理状态"])
        self.date_preview.hide()
        # 预览表不展示，但日期规则仍要算：保留信号连接，供内部提前发现非法组合
        self.period.currentTextChanged.connect(self._preview_dates)
        self.target_year.textChanged.connect(self._preview_dates)   # 边输边预览
        self.target_month_input.textChanged.connect(self._preview_dates)
        self.original_date.dateChanged.connect(self._preview_dates)
        self.date_form = None
        self._check_pdf_button = None

    def _excel(self, layout):
        """A–Q 列映射与校验要求（模板输入框在配置页的「Excel 模板」卡里）。"""
        if not hasattr(self, "template_input"):
            self.template_input = ModernLineEdit()
            self.template_input.setPlaceholderText("可选：选择本地 .xlsx；留空使用内置 A–Q 契约")
            self.template_input.setAccessibleName("Excel 模板路径")
        if not hasattr(self, "template_status"):
            self.template_status = feedback("仅使用第一张表 A–Q 标题，不导入演示行、备注行或历史商品。")
        legend = QHBoxLayout()
        legend.addWidget(text("A–Q 列映射", "sectionTitle", False))
        legend.addStretch()
        legend.addWidget(StatusIndicator("6 个必填位置", "primary"))
        legend.addWidget(StatusIndicator("1 个条件位置", "warning"))
        legend.addWidget(StatusIndicator("11 个必须留空"))
        layout.addLayout(legend)
        self.mapping_table = ModernTable(["列位置", "QuickDice 字段", "填写要求", "校验说明"])
        self.mapping_table.setMinimumHeight(280)
        self.mapping_table.setColumnWidth(0, 85)
        self.mapping_table.setColumnWidth(1, 200)
        self.mapping_table.setColumnWidth(2, 130)
        self.mapping_table.setRowCount(len(HEADERS))
        from PySide6.QtGui import QColor
        from PySide6.QtWidgets import QTableWidgetItem
        required = {0, 2, 3, 4, 9, 16}
        notes = {0:"连续正整数；数据从第 2 行开始", 1:"优先经核对的票面 Code；确认无 Code 才按有效分组规则生成", 2:"商品描述，禁止标题/备注行", 3:"固定数值 1", 4:"有效非负单价", 9:"票面英文单位", 16:"大于零的数量"}
        for row, name in enumerate(HEADERS):
            values = [chr(65+row), name.replace("\n", " "), "必填" if row in required else "条件填写" if row == 1 else "必须留空", notes.get(row, "保留列位置，数据单元格为空")]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                if col == 2:
                    item.setForeground(QColor(T.primary if row in required else T.warning if row == 1 else T.secondary))
                self.mapping_table.setItem(row, col, item)
        layout.addWidget(self.mapping_table, 1)
        layout.addWidget(text("生成工作簿包含标题行；商品从第 2 行开始。真实 ERP 上传映射与标题跳过行为仍待第二阶段验证。", "muted"))

    def _errors(self, layout):
        self.error_tabs = QTabWidget()
        active = QWidget()
        active_layout = QVBoxLayout(active)
        active_layout.setContentsMargins(0, 12, 0, 0)
        toolbar = QHBoxLayout()
        self.issue_summary = StatusIndicator("暂无异常待核实")
        toolbar.addWidget(self.issue_summary)
        toolbar.addStretch()
        self.requeue_button = action("复核后重新排队", self._manual_requeue, name="refresh")
        toolbar.addWidget(self.requeue_button)
        active_layout.addLayout(toolbar)
        self.issues_table = ModernTable(["异常类型", "严重程度", "受影响发票", "处理状态", "可用方案", "重试"])
        for col, width in [(0,190),(1,80),(3,100),(4,150),(5,55)]:
            self.issues_table.setColumnWidth(col,width)
        self.issues_table.horizontalHeader().setStretchLastSection(False)
        self.issues_table.horizontalHeader().setSectionResizeMode(2,QHeaderView.ResizeMode.Stretch)
        self.issues_table.setMinimumHeight(220)
        self.issues_table.set_empty_text("暂无异常待核实\n这里显示本地模拟任务，真实 ERP 始终未连接")
        self.issues_table.itemSelectionChanged.connect(self._show_issue)
        active_layout.addWidget(self.issues_table,1)
        self.issue_detail = QPlainTextEdit()
        self.issue_detail.setReadOnly(True)
        self.issue_detail.setMaximumHeight(140)
        self.issue_detail.setPlaceholderText("选择异常任务查看影响、状态与可执行方案。")
        active_layout.addWidget(self.issue_detail)
        active_layout.addWidget(feedback("保存状态不明确、重复发票与未知错误必须人工核实；所有恢复均为模拟，不会保存 ERP 凭证。", "warning"))
        self.error_tabs.addTab(active,"异常任务")
        policies = QWidget()
        policy_layout = QVBoxLayout(policies)
        policy_layout.setContentsMargins(0,12,0,0)
        # 模拟异常注入属于第一阶段演示功能，正式界面隐藏（保留控件供测试兼容）
        inject_wrap = QWidget()
        row = QHBoxLayout(inject_wrap)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(text("下次 Dry Run 注入", "muted", False))
        self.inject_error = ModernComboBox()
        self.inject_error.addItem("不注入异常", "")
        for code in ErrorCode:
            self.inject_error.addItem(ERROR_LABELS[code],code.value)
        row.addWidget(self.inject_error,1)
        inject_wrap.hide()
        policy_layout.addWidget(inject_wrap)
        save_row = QHBoxLayout()
        save_row.addStretch(1)
        save_row.addWidget(action("保存处理规则",self._save_recovery,True,"save"))
        policy_layout.addLayout(save_row)
        self.error_table = ModernTable(["异常分类", "启用", "模拟处理策略", "最大重试"])
        self.error_table.horizontalHeader().setSectionResizeMode(0,QHeaderView.ResizeMode.Stretch)
        self.error_table.setColumnWidth(1,100)
        self.error_table.setColumnWidth(2,190)
        self.error_table.setColumnWidth(3,100)
        self.error_table.setMinimumHeight(340)
        policy_layout.addWidget(self.error_table,1)
        policy_layout.addWidget(text("仅在可重试策略下启用重试次数。注入仅影响批次的第一项待处理任务。", "muted"))
        self.error_tabs.addTab(policies,"处理策略与注入")
        layout.addWidget(self.error_tabs,1)

    def _logs(self, layout):
        row = QHBoxLayout()
        self.log_filter = ModernComboBox()
        self.log_filter.addItems(["全部级别","INFO","WARNING","ERROR"])
        self.log_filter.setAccessibleName("日志级别筛选")
        row.addWidget(self.log_filter)
        self.log_search = ModernLineEdit()
        self.log_search.setPlaceholderText("搜索任务、错误分类或消息")
        self.log_search.setAccessibleName("搜索运行日志")
        row.addWidget(self.log_search,1)
        row.addWidget(action("刷新",lambda:self.refresh_logs(force=True),name="refresh"))
        self.log_detail_toggle = SecondaryButton("展开详细信息")
        self.log_detail_toggle.setCheckable(True)
        self.log_detail_toggle.toggled.connect(self._toggle_log_detail)
        row.addWidget(self.log_detail_toggle)
        layout.addLayout(row)
        self.log_filter.currentTextChanged.connect(lambda _:self.refresh_logs(force=True))
        self.log_search.textChanged.connect(lambda _:self.refresh_logs(force=True))
        self.logs_table = ModernTable(["时间（本地）","级别","任务名称","公司","错误分类","消息摘要"])
        for col,width in [(0,130),(1,75),(2,170),(3,170),(4,160)]:
            self.logs_table.setColumnWidth(col,width)
        self.logs_table.setMinimumHeight(230)
        self.logs_table.set_empty_text("暂无本地运行日志\n选择公司后，扫描和模拟操作会记录在这里")
        self.logs_table.itemSelectionChanged.connect(self._show_log_detail)
        layout.addWidget(self.logs_table,1)
        self.log_detail = QPlainTextEdit()
        self.log_detail.setReadOnly(True)
        self.log_detail.setMinimumHeight(100)
        self.log_detail.setMaximumHeight(190)
        self.log_detail.setPlaceholderText("选择日志行展开完整消息与结构化上下文。")
        self.log_detail.hide()
        layout.addWidget(self.log_detail)
        self.debug_info = QPlainTextEdit()
        self.debug_info.setReadOnly(True)
        self.debug_info.setMaximumHeight(90)
        self.debug_info.setPlainText(f"本地数据库：{self.store.path}\nERP 写入禁用；本地识别优先，云端调用需单独授权。日志保存在本地。")
        layout.addWidget(self.debug_info)

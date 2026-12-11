"""Recompose existing model controls; keep their handlers, stores and audit history."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QSpinBox,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QApplication,
    QHeaderView,
    QGridLayout,
    QSplitter,
    QScrollArea,
    QFrame)
from .components import (PrimaryButton,SecondaryButton,ModernLineEdit,ModernComboBox,
                         AnimatedIconButton,ModernTable)
from .patch_controls import BorderedTabs


def rebuild_agent(c):
    c.legacy_tabs=c.tabs;c.legacy_tabs.hide()
    # 保留隐藏 tabs 兼容外部调用；主界面不再显示「基础设置 / 模型测试」切换导航
    c.tabs=BorderedTabs();c.tabs.hide();c.tabs.addTab(QWidget(), 'compat')

    # 左右分栏：左边「模型平台栏」，右边「模型测试栏」（支持拖拽调宽）
    split = QSplitter(Qt.Orientation.Horizontal)
    split.setChildrenCollapsible(False)

    basic = QFrame()
    basic.setObjectName('surface')
    c.platform_pane = basic
    layout = QVBoxLayout(basic)
    layout.setContentsMargins(12, 10, 12, 10)
    layout.setSpacing(8)

    # ---------- 左侧：模型平台 ----------
    left_title = QLabel('模型平台')
    left_title.setObjectName('sectionTitle')
    layout.addWidget(left_title)
    c.card_host = QWidget()
    c.card_host.setStyleSheet('background: transparent;')
    c.card_grid = QGridLayout(c.card_host)
    c.card_grid.setContentsMargins(0, 0, 4, 0)
    c.card_grid.setHorizontalSpacing(8)
    c.card_grid.setVerticalSpacing(8)
    card_scroll = QScrollArea()
    card_scroll.setWidgetResizable(True)
    card_scroll.setFrameShape(QFrame.Shape.NoFrame)
    card_scroll.setStyleSheet('background: transparent;')
    card_scroll.setWidget(c.card_host)
    layout.addWidget(card_scroll, 1)

    # 选择与数据仍由隐藏的列表驱动，卡片的「配置/验证」按钮切换它
    c.provider_list = QListWidget()
    c.provider_list.setParent(c)
    c.provider_list.hide()
    c.provider_list.currentRowChanged.connect(c.choose_provider)

    # ---------- 识别设置（放进抽屉，点卡片「配置」打开） ----------
    settings = QWidget()
    c.settings_panel = settings
    r = QVBoxLayout(settings)
    r.setContentsMargins(0, 0, 0, 0)
    r.setSpacing(8)
    c.platform_title = QLabel('请先在配置文件中选择公司')
    c.platform_title.setObjectName('sectionTitle')
    c.platform_title.setWordWrap(True)
    heading = QHBoxLayout()
    heading.addWidget(c.platform_title, 1)
    c.website = AnimatedIconButton('external-link', '打开官方网站')
    c.website.clicked.connect(c.open_website)
    heading.addWidget(c.website)
    r.addLayout(heading)

    key_row = QHBoxLayout()
    key_box = QVBoxLayout()
    key_box.setSpacing(4)
    key_box.addWidget(QLabel('API Key（存入 Windows 凭据管理器，不落明文）'))
    c.key.setParent(c)
    key_box.addWidget(c.key)
    key_row.addLayout(key_box, 1)
    save_key = SecondaryButton('保存密钥')
    save_key.clicked.connect(c.save_key)
    key_row.addWidget(save_key, 0, Qt.AlignmentFlag.AlignBottom)
    r.addLayout(key_row)

    endpoint_row = QHBoxLayout()
    endpoint_box = QVBoxLayout()
    endpoint_box.setSpacing(4)
    endpoint_box.addWidget(QLabel('服务地址'))
    c.endpoint_input = ModernLineEdit()
    endpoint_box.addWidget(c.endpoint_input)
    endpoint_row.addLayout(endpoint_box, 1)
    copy = SecondaryButton('复制')
    copy.clicked.connect(lambda: QApplication.clipboard().setText(c.endpoint_input.text()))
    endpoint_row.addWidget(copy, 0, Qt.AlignmentFlag.AlignBottom)
    r.addLayout(endpoint_row)

    action_row = QHBoxLayout()
    for widget in (c.verify_button,):
        action_row.addWidget(widget)
    c.apply_platform_button = PrimaryButton('应用平台')
    c.apply_platform_button.clicked.connect(c.apply_platform)
    action_row.addWidget(c.apply_platform_button)
    action_row.addStretch()
    r.addLayout(action_row)

    status_row = QHBoxLayout()
    status_row.addWidget(c.connection, 1)
    c.verified_time = QLabel('最近成功验证：尚无')
    c.verified_time.setWordWrap(True)
    status_row.addWidget(c.verified_time)
    r.addLayout(status_row)
    c.platform_note = QLabel('')
    c.platform_note.setWordWrap(True)
    c.platform_note.setObjectName('muted')
    r.addWidget(c.platform_note)

    from .model_parameters import ModelParameters
    c.parameters = ModelParameters(c)
    r.addWidget(c.parameters)
    layout.addStretch()

    for control in (c.profiles, c.kind, c.label):
        control.setParent(c)
        control.hide()
    c.add_profile_toggle = SecondaryButton('新增平台配置')
    c.add_profile_form = QWidget()
    extra = QVBoxLayout(c.add_profile_form)
    extra.setContentsMargins(0, 0, 0, 0)
    c.kind.clear()
    from ..vision.registry import vision_platforms, VISION_CAPABLE
    for p in vision_platforms():
        suffix = '' if VISION_CAPABLE.get(p.id) == 'vision' or p.id == 'compatible' else '（OpenAI 兼容）'
        c.kind.addItem(p.name + suffix, p.id)
    extra.addWidget(c.kind)
    extra.addWidget(c.label)
    add = SecondaryButton('添加配置')
    add.clicked.connect(c.add_profile)
    extra.addWidget(add)
    # 「新增平台配置」已取消：自定义 OpenAI-Compatible 已是一张卡
    c.add_profile_toggle.hide()
    c.add_profile_form.hide()

    # ---------- 右侧：模型测试 ----------
    testing = QFrame()
    testing.setObjectName('surface')
    c.testing_pane = testing
    t = QVBoxLayout(testing)
    t.setContentsMargins(12, 10, 12, 10)
    t.setSpacing(8)
    right_title = QLabel('模型测试')
    right_title.setObjectName('sectionTitle')
    t.addWidget(right_title)
    row=QHBoxLayout();c.test_profiles=ModernComboBox();c.test_models=ModernComboBox()
    c.test_profiles.setPlaceholderText('请先验证并应用平台');c.test_models.setPlaceholderText('请先选择已应用平台')
    row.addWidget(QLabel('平台'));row.addWidget(c.test_profiles,1);row.addWidget(QLabel('模型'));row.addWidget(c.test_models,1);t.addLayout(row)
    c.test_profiles.currentIndexChanged.connect(c.choose_test_profile);c.test_models.currentIndexChanged.connect(c.choose_test_model)
    c.test_model.setParent(c);c.test_model.hide()
    # 以下控件仍被 ModelCenter 的测试流程引用，但客户版不展示（开发者诊断已移除）
    diagnostics = QWidget(); diagnostic_layout = QVBoxLayout(diagnostics)
    manual=QHBoxLayout();manual.addWidget(c.manual,1);b=SecondaryButton('添加模型 ID');b.clicked.connect(c.manual_model);manual.addWidget(b);diagnostic_layout.addLayout(manual)
    c.mode.clear()
    for title,key in [('完整多模态测试（合成多页发票）','multimodal_suite'),('仅模型可访问','access'),('文字输入','text'),('图片输入','image'),('JSON 结构化输出','structured'),('原生 PDF（合成）','pdf'),('多页合成发票字段','synthetic_invoice'),('模糊 Code 合成发票','blurred_invoice'),('最小合成发票字段','invoice')]:c.mode.addItem(title,key)
    c.quick_title=QLabel('请选择模型');c.quick_title.setObjectName('sectionTitle');c.quick_title.setWordWrap(True);t.addWidget(c.quick_title)
    c.quick_table=ModernTable(['检查项目','测试结果']);c.quick_table.setWordWrap(True);c.quick_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    t.addWidget(c.quick_table,1);t.addWidget(c.test_status)
    notice=QLabel('验证只使用虚构文字和小图片。模型调用可能产生费用，不会上传真实发票。');notice.setWordWrap(True);t.addWidget(notice)
    row=QHBoxLayout();c.test_button=PrimaryButton('验证模型');c.test_button.clicked.connect(lambda:c.start('quick'));row.addWidget(c.test_button);row.addWidget(c.cancel)
    c.apply_model_button=SecondaryButton('设为默认模型');c.apply_model_button.clicked.connect(c.apply_model);row.addWidget(c.apply_model_button);row.addStretch();t.addLayout(row)
    row=QHBoxLayout();row.addWidget(c.mode,1);b=SecondaryButton('授权完整 / 单项测试');b.clicked.connect(lambda:c.start(c.mode.currentData()));row.addWidget(b);diagnostic_layout.addLayout(row)
    diagnostic_layout.addWidget(c.model_table,1);diagnostic_layout.addWidget(c.stage_table,1)
    limits=QHBoxLayout();c.test_limit=QSpinBox();c.test_limit.setRange(1,6);c.test_limit.setValue(6);limits.addWidget(QLabel('合成请求上限'));limits.addWidget(c.test_limit)
    c.test_budget=ModernLineEdit('1.00');limits.addWidget(QLabel('共享批次预算 USD'));limits.addWidget(c.test_budget,1);diagnostic_layout.addLayout(limits)
    c.model_table.setHorizontalHeaderLabels(['模型名称','模型 ID','可用状态','视觉能力','结构化能力','最近测试'])
    for table in (c.model_table,c.stage_table):
        table.setWordWrap(True);table.horizontalHeader().setStretchLastSection(False)
        for i in range(table.columnCount()):table.horizontalHeader().setSectionResizeMode(i,QHeaderView.ResizeMode.Stretch)
    split.addWidget(basic)
    split.addWidget(testing)
    split.setStretchFactor(0, 1)
    split.setStretchFactor(1, 2)
    split.setSizes([330, 770])
    c.layout().addWidget(split, 1)
    diagnostics.hide();c.diagnostic_area=diagnostics

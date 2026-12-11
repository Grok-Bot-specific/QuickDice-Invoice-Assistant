"""Independent model center. Nothing connects until a user authorizes an action."""
import json, sys, uuid, getpass
from pathlib import Path
from PySide6.QtCore import QProcess,QProcessEnvironment,QTimer,QUrl,Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QTabWidget,
    QTableWidgetItem,
    QListWidgetItem)
from .components import ModernComboBox,ModernLineEdit,ModernTable,PrimaryButton,SecondaryButton,ModernDialog
from ..vision.model_catalog import CatalogStore
from ..scanner import PROJECT_ROOT
from ..vision.registry import info


class ModelCenter(QWidget):
    def __init__(self,review):
        super().__init__();self.review=review;self.store=CatalogStore(review.window.store.path.parent/'model-center.sqlite3');self.process=None;self.rows=[];self.loading=False
        outer=QVBoxLayout(self);outer.setContentsMargins(0,0,0,0)
        self.tabs=QTabWidget();outer.addWidget(self.tabs,1)
        platform=QWidget();l=QVBoxLayout(platform)
        self.profiles=ModernComboBox();self.profiles.currentIndexChanged.connect(self.profile_changed);l.addWidget(QLabel('当前公司的 AI 平台'));l.addWidget(self.profiles)
        add=QHBoxLayout();self.kind=ModernComboBox()
        for name,key in [('Google Gemini','gemini'),('DeepSeek（枚举适配）','deepseek'),('其他平台（手动记录）','manual')]:self.kind.addItem(name,key)
        self.kind.setMinimumWidth(215)
        self.label=ModernLineEdit();self.label.setPlaceholderText('平台显示名称')
        button=SecondaryButton('添加平台');button.clicked.connect(self.add_profile)
        add.addWidget(self.kind);add.addWidget(self.label,1);add.addWidget(button);l.addLayout(add)
        self.key=ModernLineEdit();self.key.setEchoMode(QLineEdit.EchoMode.Password);self.key.setPlaceholderText('输入或更新 API Key；不会显示已有密钥');l.addWidget(self.key)
        row=QHBoxLayout()
        for name,callback in [('安全保存密钥',self.save_key),('删除密钥',self.remove_key),('验证连接并发现模型',lambda:self.start('discover'))]:
            button=SecondaryButton(name);button.clicked.connect(callback);row.addWidget(button)
            if name.startswith('验证'):self.verify_button=button
        l.addLayout(row);self.connection=QLabel('尚未验证连接');self.connection.setWordWrap(True);l.addWidget(self.connection)
        l.addWidget(QLabel('密钥存入 Windows 凭据管理器。保存密钥不会联网；连接验证不包含发票。'))
        l.addStretch();self.tabs.addTab(platform,'平台与 API')
        discovery=QWidget();d=QVBoxLayout(discovery)
        self.model_table=ModernTable(['模型名称','模型 ID','官方声明输入','视觉状态','结构化状态','最近测试'])
        self.model_table.setWordWrap(True);self.model_table.itemSelectionChanged.connect(self.select_model);d.addWidget(self.model_table,1)
        manual=QHBoxLayout();self.manual=ModernLineEdit();self.manual.setPlaceholderText('手动模型 ID（不代表可用）');manual.addWidget(self.manual,1)
        button=SecondaryButton('添加模型 ID');button.clicked.connect(self.manual_model);manual.addWidget(button);d.addLayout(manual)
        notice=QLabel('官方列表没有声明的能力保持未知。列出模型不代表能读取扫描发票；列表失败不会创建示例模型。');notice.setWordWrap(True);d.addWidget(notice)
        self.tabs.addTab(discovery,'模型发现')
        testing=QWidget();t=QVBoxLayout(testing)
        self.test_model=ModernLineEdit();self.test_model.setPlaceholderText('选择模型或输入其准确 ID');t.addWidget(QLabel('本次测试模型'));t.addWidget(self.test_model)
        self.mode=ModernComboBox()
        for name,key in [('仅验证模型可访问','access'),('合成文字调用','text'),('合成图片调用','image'),('结构化输出','structured'),('综合合成测试','all')]:self.mode.addItem(name,key)
        t.addWidget(self.mode);self.actor=ModernLineEdit();self.actor.setPlaceholderText('可选：测试授权人，留空使用当前 Windows 账户')
        row=QHBoxLayout();test=PrimaryButton('授权并测试此模型');test.clicked.connect(lambda:self.start(self.mode.currentData()));row.addWidget(test)
        self.cancel=SecondaryButton('取消测试');self.cancel.clicked.connect(self.stop);self.cancel.setEnabled(False);row.addWidget(self.cancel);t.addLayout(row)
        self.test_status=QLabel('未测试。所有生成测试只使用程序内合成文字或图片，不会读取真实发票。');self.test_status.setWordWrap(True);t.addWidget(self.test_status)
        self.stage_table=ModernTable(['验证项目','最近结果','说明']);t.addWidget(self.stage_table,1)
        self.tabs.addTab(testing,'模型可用性测试')
        # 客户版不展示开发者诊断（实验记录、价格、授权人、预算）
        self.advanced_tabs = QTabWidget()
        self.advanced_tabs.hide()


        from .agent_layout import rebuild_agent
        rebuild_agent(self)
        self.company_changed()

    def company(self):return str(self.review.window._require_company())
    def selected(self):return self.profiles.currentData()
    def company_changed(self):
        self.key.clear();self.actor.clear();self.test_model.clear();self.manual.clear();self.model_table.setRowCount(0);self.stage_table.setRowCount(0);getattr(self,'technical',None) and self.technical.clear()
        self.loading=True;self.profiles.clear()
        if self.review.window.company_id is not None:
            self.store.ensure_registry(self.company())
            for p in self.store.profiles(self.company()):self.profiles.addItem(p['label'],p['id'])
        else:
            self.provider_list.clear();self.rebuild_platform_cards()  # 没有公司：显示空状态提示
        self.loading=False;self.profile_changed()
    def profile_changed(self,*_):
        if self.loading:return
        self.key.clear();self.test_model.clear();self.stage_table.setRowCount(0)
        if not self.selected():self.connection.setText('请先选择公司');return
        profile=self.store.profile(self.company(),self.selected());self.connection.setText(profile['status'])
        if 'http_401' in profile['status']:self.connection.setText('凭据验证失败，请检查 API Key。')
        elif 'http_403' in profile['status']:self.connection.setText('当前账户没有访问权限，请检查平台授权。')
        elif 'http_429' in profile['status']:self.connection.setText('平台请求受限；没有自动重试。')
        metadata=info(profile['kind']);setup=self.store.setup(self.company(),self.selected())
        self.platform_title.setText(profile['label']);self.website.setEnabled(bool(metadata.website))
        if setup['verification_kind']=='real' and '未完成' in profile['status']:self.connection.setText('连接已验证，模型列表暂不可用。可手动添加 ID 后测试。')
        self.endpoint_input.setText(setup['endpoint'] or metadata.base_url);self.endpoint_input.setReadOnly(not metadata.custom_endpoint)
        self.endpoint_input.setClearButtonEnabled(metadata.custom_endpoint)
        self.verified_time.setText('最近成功验证：'+(setup['verified_at'] or '尚无')+('（模拟，不能应用）' if setup['verification_kind']=='simulated' else ''))
        self.verify_button.setEnabled(metadata.adapter!='candidate')
        self.platform_note.setText({'vision':'已接入图片与 JSON 调用；当前账号及模型能力仍须真实测试。真实发票需要逐页/区域授权。','metadata':'仅查询适配，生成尚未适配。','candidate':'候选平台：尚未实现 API 适配，不会发送请求；可安全保存本地配置。'}[metadata.adapter])
        self.apply_platform_button.setEnabled(bool(setup['verified_at'] and setup['verification_kind']=='real' and metadata.adapter!='candidate'))
        self.refresh()
        self.refresh_flow()
    def add_profile(self):
        try:
            ident=self.store.add(self.company(),self.kind.currentData(),self.label.text());self.company_changed();self.profiles.setCurrentIndex(self.profiles.findData(ident));self.label.clear()
        except ValueError as exc:self.review.window._error(str(exc))
    def save_key(self):
        try:
            self.save_endpoint()
            self.review.ai_settings.vault.put(self.company(),self.selected(),self.key.text().strip());self.key.clear()
            self.store.invalidate(self.company(),self.selected())
            self.store.status(self.company(),self.selected(),'已保存安全凭据；尚未验证')
            self.store.credential_status(self.company(),self.selected(),True)
            if self.selected()=='gemini':self.review.ai_settings.ledger.save(self.company(),self.review.ai_settings.ledger.settings(self.company()))
            self.profile_changed();self.review.ai_settings.refresh()
        except Exception:self.key.clear();self.review.window._error('密钥未保存。Windows 安全存储不可用或尚未选择平台；没有明文备用方式。')
    def remove_key(self):
        try:
            self.review.ai_settings.vault.delete(self.company(),self.selected());self.key.clear();self.store.status(self.company(),self.selected(),'密钥已删除；旧验证状态不代表当前凭据')
            self.store.invalidate(self.company(),self.selected())
            if self.selected()=='gemini':self.review.ai_settings.ledger.save(self.company(),self.review.ai_settings.ledger.settings(self.company()))
            self.store.credential_status(self.company(),self.selected(),False)
            self.profile_changed();self.review.ai_settings.refresh()
        except Exception:self.review.window._error('无法删除当前平台凭据')
    def confirm_remove_key(self):
        if ModernDialog.confirm(self,'删除平台密钥','删除后连接和默认模型状态将失效；历史记录保留。','删除密钥'):self.remove_key()
    def save_endpoint(self):
        p=self.store.profile(self.company(),self.selected())
        if info(p['kind']).custom_endpoint:self.store.endpoint(self.company(),self.selected(),self.endpoint_input.text())
    def open_platform(self, row: int, name: str = "") -> None:
        """选中平台并打开识别设置抽屉。"""
        self.provider_list.setCurrentRow(row)
        from .drawers import PlatformDrawer
        panel = getattr(self, "settings_panel", None)
        if panel is None:
            return
        if not hasattr(self, "platform_drawer"):
            self.platform_drawer = PlatformDrawer(self.review.window, panel)
        self.platform_drawer.open_for(name or self.platform_title.text())

    def rebuild_platform_cards(self):
        """把平台列表渲染成卡片：名称 / 状态 / 一句话说明 / 操作按钮。"""
        grid = getattr(self, "card_grid", None)
        if grid is None:
            return
        from PySide6.QtWidgets import QFrame
        while grid.count():
            item = grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        cards = []
        for i in range(self.provider_list.count()):
            label = self.provider_list.item(i).text()
            lines = label.split("\n")
            name = lines[0]
            detail = lines[1] if len(lines) > 1 else ""
            card = QFrame()
            card.setObjectName("platformCard")
            card.setMinimumWidth(180)
            card.setFrameShape(QFrame.Shape.NoFrame)
            card.setStyleSheet(
                "#platformCard{background:#FFFFFF;border:1px solid #DDE3EC;border-radius:8px;}")
            box = QVBoxLayout(card)
            box.setContentsMargins(10, 8, 10, 8)
            box.setSpacing(4)
            head = QHBoxLayout()
            title = QLabel(name)
            title.setStyleSheet("font-weight:600;font-size:14px;color:#1A365D;")
            title.setMinimumWidth(0)
            title.setWordWrap(True)
            head.addWidget(title, 1)
            ready = "已启用" if "已验证" in detail and "未验证" not in detail else (
                "已配置" if "凭据已保存" in detail else "未启用")
            badge = QLabel(ready)
            badge.setStyleSheet(
                "padding:1px 8px;border-radius:6px;font-size:11px;"
                + ("background:#ECFDF5;color:#1E7E34;" if ready != "未启用"
                   else "background:#F1F5F9;color:#5A6B82;"))
            head.addWidget(badge)
            box.addLayout(head)
            note = QLabel(detail.replace(" · ", "　"))
            note.setWordWrap(True)
            note.setStyleSheet("color:#5A6B82;font-size:11px;")
            box.addWidget(note)
            action = SecondaryButton("配置")
            action.clicked.connect(lambda _=False, row=i, n=name: self.open_platform(row, n))
            box.addWidget(action, 0, Qt.AlignmentFlag.AlignRight)
            cards.append(card)
        if not cards:
            # 平台列表按公司生成：全新安装还没建公司时，这里给一句提示，不能空白一片像坏了
            hint = QLabel("还没有公司。\n请先到「配置」页填写公司名称并保存，这里就会列出可用的模型平台。")
            hint.setObjectName("platformEmptyHint")
            hint.setWordWrap(True)
            hint.setStyleSheet("color:#5A6B82;font-size:13px;padding:12px 4px;")
            cards.append(hint)
        # 左小右大布局下，左侧平台栏单列铺满最整齐
        for index, card in enumerate(cards):
            grid.addWidget(card, index, 0)
        grid.setRowStretch(len(cards), 1)
        grid.setColumnStretch(0, 1)

    def choose_provider(self,row):
        if not self.process and not self.loading and row>=0:self.profiles.setCurrentIndex(row)
    def open_website(self):
        if self.selected():
            url=info(self.store.profile(self.company(),self.selected())['kind']).website
            if url:QDesktopServices.openUrl(QUrl(url))
    def open_advanced(self,index):
        # 开发者诊断已从客户版移除，此入口仅保留签名，避免旧调用报错
        return
    def new_probe_batch(self):
        try:
            from ..vision.probe_budget import group
            from ..vision.config import money
            cap=money(self.test_budget.text())
            if cap<=0:raise ValueError('预算须大于零')
            if ModernDialog.confirm(self,'新合成预算批次',f'为当前公司新建共享 USD {cap} 批次。Gemini / DeepSeek 共用该上限，旧费用及未知占用保留。此操作不授权发送真实发票。','新建合成批次'):
                group(self.store,self.company(),str(cap),create=True);self.test_status.setText('新共享批次已建立；尚未发送请求，测试仍需授权。')
        except ValueError as exc:self.review.window._error(str(exc))
    def apply_platform(self):
        try:
            self.save_endpoint();self.store.apply_platform(self.company(),self.selected());self.profile_changed()
            self.review.window.toast.notify('平台已应用，请继续测试模型')
        except ValueError as exc:self.review.window._error(str(exc))
    def apply_model(self):
        try:
            from dataclasses import replace
            model=self.test_model.text().strip();self.store.require_model(self.company(),self.selected(),model)
            settings=self.review.ai_settings;kind=self.store.profile(self.company(),self.selected())['kind'];config=replace(settings.read(),model=model,provider=kind,profile=self.selected()).validate()
            params=self.parameters.current(model)
            if params:
                config=replace(config,max_output_tokens=params['output'])
                if params.get('pricing_checked'):config=replace(config,input_usd_per_million=params['input'],output_usd_per_million=params['output_rate'],pricing_model=model,pricing_checked_on=params['checked_on'],pricing_source='https://ai.google.dev/gemini-api/docs/pricing' if kind=='gemini' else 'https://api-docs.deepseek.com/quick_start/pricing/')
            settings.ledger.save(self.company(),config);self.store.apply_model(self.company(),self.selected(),model);settings.load()
            self.review.window.toast.notify('默认模型已保存；云端传输仍需单独授权');self.review.window._refresh_workflow()
        except ValueError as exc:self.review.window._error(str(exc))
        except Exception:self.review.window._error('默认模型未完整保存；请检查本地配置，未发出任何请求。')
    def refresh_flow(self):
        if self.review.window.company_id is None:return
        self.loading=True;self.provider_list.clear();company=self.company()
        from ..vision.registry import VISION_CAPABLE
        for p in self.store.profiles(company):
            if p['kind'] not in VISION_CAPABLE and p['kind'] != 'manual':
                continue
            setup=self.store.setup(company,p['id']);metadata=info(p['kind'])
            configured=self.store.credential_status(company,p['id'])
            state='API 连接已验证' if setup['verification_kind']=='real' and setup['verified_at'] else 'API 连接未验证'
            label=p['label']+'\n'+{'vision':'已适配','metadata':'仅查询适配','candidate':'候选 / 未适配'}[metadata.adapter]+' · '+('凭据已保存' if configured else '凭据待确认' if configured is None else '未配置')+' · '+state
            item=QListWidgetItem(label);item.setToolTip(label+'\n'+(metadata.website or '用户自定义地址'))
            from PySide6.QtCore import QSize
            item.setSizeHint(QSize(100,62));self.provider_list.addItem(item)
        self.provider_list.setCurrentRow(self.profiles.currentIndex());self.loading=False
        self.rebuild_platform_cards()
        old=self.test_profiles.currentData();self.test_profiles.blockSignals(True);self.test_profiles.clear()
        for p in self.store.eligible_profiles(company):self.test_profiles.addItem(p['label'],p['id'])
        index=self.test_profiles.findData(self.selected());self.test_profiles.setCurrentIndex(index if index>=0 else self.test_profiles.findData(old));self.test_profiles.blockSignals(False)
        self.refresh_test_models()
        self.parameters.load(self.test_model.text() or None)
        eligible=any(p['id']==self.selected() for p in self.store.eligible_profiles(company))
        self.test_button.setEnabled(eligible);self.apply_model_button.setEnabled(eligible)
        model=next((m for m in self.rows if m['id']==self.test_model.text()),None)
        self.show_quick(json.loads(model['tests']) if model else {})
    def refresh_test_models(self):
        old=self.test_model.text();self.test_models.blockSignals(True);self.test_models.clear()
        if self.test_profiles.currentData()==self.selected():
            for m in sorted(self.rows,key=lambda r:('flash' not in r['id'].lower(),r['id'])):self.test_models.addItem(m['id'],m['id'])
        index=self.test_models.findData(old);self.test_models.setCurrentIndex(index if index>=0 else (0 if self.test_models.count() else -1));self.test_models.blockSignals(False)
        self.choose_test_model()
    def choose_test_profile(self,*_):
        ident=self.test_profiles.currentData()
        if ident:self.profiles.setCurrentIndex(self.profiles.findData(ident))
    def choose_test_model(self,*_):
        model=self.test_models.currentData();self.test_model.setText(model or '')
        row=next((m for m in self.rows if m['id']==model),None)
        self.show_stages(json.loads(row['tests']) if row else {})
        if model:self.parameters.load(model)
        self.show_quick(json.loads(row['tests']) if row else {})
    def manual_model(self):
        try:self.store.upsert(self.company(),self.selected(),self.manual.text().strip(),self.manual.text().strip(),None,{'origin':'manual_unverified'});self.refresh();self.refresh_flow()
        except ValueError as exc:self.review.window._error(str(exc))
    def refresh(self):
        if not self.selected():return
        self.rows=self.store.models(self.company(),self.selected());self.model_table.setRowCount(len(self.rows))
        for row,m in enumerate(self.rows):
            inputs=json.loads(m['inputs']);tests=json.loads(m['tests'])
            def label(key):
                value=tests.get(key,{});status=value.get('status','待测试')
                status={'passed':'测试成功','failed':'测试失败','failed_or_interrupted':'失败或中断','unsupported':'不支持','unknown':'无法确定'}.get(status,status)
                return ('模拟 · ' if value.get('simulated') else '')+status
            image=label('image')+' · 声明 '+('/'.join(inputs) if inputs else '未知');structured=label('structured')
            values=(m['label'],m['id'],label('accessible'),image,structured,(self.store.last_test(self.company(),self.selected(),m['id']) or '历史结果，时间未知') if tests else '未测试')
            for col,value in enumerate(values):
                item=QTableWidgetItem(value);item.setToolTip(value);self.model_table.setItem(row,col,item)
        self.model_table.resizeRowsToContents()
        # 实验记录表已随开发者诊断移除；这里只保留数据供内部使用
        self.records=self.store.records(self.company())
        experiments=getattr(self,'experiments',None)
        if experiments is not None:
            experiments.setRowCount(len(self.records))
            for row,m in enumerate(self.records):
                for col,value in enumerate((m['created'],m['model'] or m['mode'],m['state'],'费用未知（快速验证）' if m['mode']=='quick' else m['held'])):experiments.setItem(row,col,QTableWidgetItem(value))
    def select_model(self):
        row=self.model_table.currentRow()
        if 0<=row<len(self.rows):
            self.test_model.setText(self.rows[row]['id']);self.test_models.setCurrentIndex(self.test_models.findData(self.rows[row]['id']));self.show_stages(json.loads(self.rows[row]['tests']))
            for record in getattr(self,'records',[]):
                if record['profile']!=self.selected() or record['model']!=self.rows[row]['id']:continue
                detail=json.loads(record['details']);steps=detail.get('steps',{})
                if not steps:continue
                tokens=sum(v.get('usage',{}).get('totalTokenCount',0) for k,v in steps.items() if isinstance(v,dict) and not(k=='invoice' and ('synthetic_invoice' in steps or 'blurred_invoice' in steps)))
                self.show_quick(json.loads(self.rows[row]['tests']))
                break
    def show_quick(self,tests):
        if not hasattr(self,'quick_table') or not self.selected():return
        from .probe_status import rows,summary
        model=self.test_model.text();record=next((m for m in self.rows if m['id']==model),None)
        self.quick_title.setText('模型：'+(record['label'] if record else model or '请选择模型'))
        self.quick_title.setToolTip(model)
        self.quick_table.setRowCount(5)
        for i,values in enumerate(rows(tests,self.store.profile(self.company(),self.selected())['kind'])):
            for j,value in enumerate(values):self.quick_table.setItem(i,j,QTableWidgetItem(value))
        self.quick_table.resizeRowsToContents();self.test_status.setText(summary(tests))
        self.test_button.setText('重新验证模型' if tests else '验证模型')
        try:self.store.require_model(self.company(),self.selected(),model);valid=True
        except ValueError:valid=False
        self.apply_model_button.setEnabled(valid and not self.process)
    def show_stages(self,tests):
        names={'accessible':'模型访问验证','text':'文字生成功能','image':'图片理解能力','structured':'JSON 结构化输出','invoice':'发票字段测试（合成）','pdf':'原生 PDF 理解'}
        self.stage_table.setRowCount(8)
        setup=self.store.setup(self.company(),self.selected())
        credential_state='API 连接已验证' if setup['verification_kind']=='real' else '模拟验证，不能应用' if setup['verification_kind']=='simulated' else '未验证'
        for col,value in enumerate(('API 连接（元数据接口）',credential_state,'不代表模型具备发票识别能力')):self.stage_table.setItem(0,col,QTableWidgetItem(value))
        for row,(key,label) in enumerate(names.items(),1):
            state=tests.get(key,{}).get('status','未测试')
            state={'passed':'测试成功','failed':'测试失败','failed_or_interrupted':'失败或中断','unsupported':'不支持','unknown':'无法确定'}.get(state,state)
            if state=='未测试' and self.store.profile(self.company(),self.selected())['kind']=='deepseek' and key=='pdf':state='未适配；请使用页面图片'
            if tests.get(key,{}).get('simulated'):state='模拟 · '+state
            for col,value in enumerate((label,state,'合成测试通过也不代表真实扫描发票准确')):self.stage_table.setItem(row,col,QTableWidgetItem(value))
        default=self.store.default(self.company());active=bool(default and default['profile']==self.selected() and default['model']==self.test_model.text())
        for col,value in enumerate(('默认识别模型','已选择' if active else '未选择','需全部必要能力通过；上传仍须单独授权')):self.stage_table.setItem(7,col,QTableWidgetItem(value))
        self.show_quick(tests)
    def record_selected(self):
        row=self.experiments.currentRow()
        pass  # 技术详情已随开发者诊断移除
    def start(self,mode):
        if self.process:return
        if self.review.process or self.review.window.thread:
            self.review.window._error('请等待当前发票任务结束，再验证或测试模型。');return
        try:
            company=self.company();profile=self.selected();model=self.test_model.text().strip() if mode!='discover' else ''
            if mode=='discover' and self.key.text().strip():self.save_key()
            if mode!='discover' and not any(p['id']==profile for p in self.store.eligible_profiles(company)):raise ValueError('请先验证并应用平台；尚未发出模型请求')
            if mode=='quick' and not any(m['id']==model for m in self.rows):raise ValueError('请选择当前平台已发现的模型')
            actor=self.actor.text().strip() or 'windows:'+getpass.getuser()
            rates=None;output_limit=8192 if mode in ('synthetic_invoice','blurred_invoice','multimodal_suite','pdf') else 512
            if mode not in ('discover','access','quick'):
                try:quote=self.review.ai_settings.read()
                except ValueError:quote=None
                if quote and quote.model==model and quote.pricing_checked_on and quote.pricing_source.startswith('https://ai.google.dev/'):
                    rates={'model':model,'input':quote.input_usd_per_million,'output':quote.output_usd_per_million}
                else:
                    from ..vision.model_catalog import reference_quote
                    rates=reference_quote(model)
                saved=self.parameters.current(model)
                if saved:
                    output_limit=saved['output']
                    if saved.get('pricing_checked'):rates={'model':model,'input':saved['input'],'output':saved['output_rate']}
                if rates is None:raise ValueError('所选模型缺少已核对价格，请在高级区填写；元数据查询可单独执行')
            from ..vision.probe_budget import status
            with self.store.db() as db:old_group=db.execute('SELECT group_id FROM probe_current WHERE company=?',(company,)).fetchone()
            remaining=status(self.store,company,old_group[0]) if old_group else None
            message=f"接收平台：{self.profiles.currentText()}\n模型：{model or '官方模型列表'}\n授权账户：{actor}\n范围：仅模型元数据查询或程序内合成文字/图片/PDF，不含任何真实发票。\n最多 {self.test_limit.value()} 次请求；单次上限 USD {self.test_budget.text()}。\n共享批次：{remaining or '尚未建立，将使用该上限建立共享批次'}\n未知费用保留占用，不自动重试。\n是否明确授权本次操作？"
            if mode=='quick':message=f"将通过外部 API 验证 {self.profiles.currentText()} 的 {model}。\n仅发送虚构文字和小图片，不含真实发票。\n调用可能产生费用，费用未知；限制请求与输出，不保证具体美元金额。\n是否授权本次验证？"
            if not ModernDialog.confirm(self,'验证模型' if mode=='quick' else '授权模型连接 / 合成测试',message,'授权本次验证' if mode=='quick' else '仅授权本次测试'):return
            from ..vision.probe_budget import group
            shared='' if mode=='quick' else group(self.store,company,self.test_budget.text())
            self.cancel_file=PROJECT_ROOT/'.work-tmp'/('model-probe-'+uuid.uuid4().hex);self.cancel_file.parent.mkdir(exist_ok=True)
            args=['-m','quickdice.vision.catalog_worker','--database',str(self.store.path),'--data-dir',str(self.review.window.store.path.parent.resolve()),
                '--company',company,'--profile',profile,'--mode',mode,'--model',model,'--actor',actor,'--cancel',str(self.cancel_file),
                '--budget',self.test_budget.text(),'--max-requests',str(self.test_limit.value()),'--rates',json.dumps(rates),'--output-limit',str(output_limit),'--budget-group',shared,'--approved']
            process=QProcess(self);env=QProcessEnvironment.systemEnvironment();env.insert('PYTHONPATH',str(PROJECT_ROOT/'src'));env.insert('PYTHONUTF8','1');process.setProcessEnvironment(env)
            process.setProgram(str(Path(sys.executable).with_name('python.exe')));process.setArguments(args);process.setWorkingDirectory(str(PROJECT_ROOT))
            self.buffer='';self.event_buffer='';self.probe_mode=mode;process.readyReadStandardOutput.connect(self.read_output);process.finished.connect(self.finished);process.errorOccurred.connect(self.process_error)
            self.process=process;self.cancel.setEnabled(True);self.profiles.setEnabled(False)
            self.probe_controls(True)
            self.review.window.company_box.setEnabled(False);self.review.window.company_save.setEnabled(False)
            if mode=='quick':
                for row in range(4):self.quick_table.setItem(row,1,QTableWidgetItem('未测试'))
            self.test_status.setText('后台测试中；只发送授权的元数据或合成内容。');process.start()
        except ValueError as exc:self.review.window._error(str(exc))
        except Exception:self.review.window._error('测试未启动，请检查平台与安全凭据；没有明文备用方式。')
    def read_output(self):
        chunk=bytes(self.process.readAllStandardOutput()).decode('utf-8','replace');self.buffer+=chunk;self.event_buffer=getattr(self,'event_buffer','')+chunk
        while '\n' in self.event_buffer:
            line,self.event_buffer=self.event_buffer.split('\n',1)
            try:event=json.loads(line)
            except ValueError:continue
            if event.get('event')=='probe_progress':
                label={'credentials':'连接平台','accessible':'访问模型','text':'文字生成','image':'图片理解','structured':'JSON 结构化输出'}.get(event['stage'],'验证模型')
                self.test_status.setText(label+'：'+('验证中…' if event['state']=='running' else '已完成本项检查'))
                index={'credentials':0,'accessible':0,'text':1,'image':2,'structured':3}.get(event['stage'])
                if index is not None:self.quick_table.setItem(index,1,QTableWidgetItem('验证中…' if event['state']=='running' else '失败' if event['state']=='failed' else '已完成 · 等待汇总'))
    def finished(self,*_):
        if self.process is None:return
        tested_model=self.test_model.text()
        self.read_output()
        try:
            result=json.loads(self.buffer.strip().splitlines()[-1]);record=result.get('result',{})
            steps=record.get('steps',{});tokens=sum(v.get('usage',{}).get('totalTokenCount',0) for k,v in steps.items() if isinstance(v,dict) and not(k=='invoice' and ('synthetic_invoice' in steps or 'blurred_invoice' in steps)))
            from .probe_status import summary,reason
            message=summary(steps) if result.get('ok') else reason(result.get('error'))
            if result.get('result',{}).get('steps',{}).get('partial'):self.test_status.setText('仅获取部分模型，达到本次查询上限。列表未必完整，可手动添加其他模型 ID。')
        except Exception:
            if getattr(self,'probe_mode',None)=='quick':
                from ..vision.quick_probe import recover_interrupted
                recover_interrupted(self.store,self.company(),self.selected(),self.test_model.text())
            message='验证中断，请手动重新验证；已发出的请求可能计费。'
        self.process.deleteLater();self.process=None;self.cancel.setEnabled(False);self.profiles.setEnabled(True)
        self.probe_controls(False)
        self.review.window.company_box.setEnabled(True);self.review.window.company_save.setEnabled(True);self.profile_changed()
        index=self.test_models.findData(tested_model)
        if index>=0:self.test_models.setCurrentIndex(index)
        self.test_status.setText(message)
    def process_error(self,error):
        self.test_status.setText('测试进程无法启动；没有自动重试')
        if error==QProcess.ProcessError.FailedToStart and self.process:
            self.process.deleteLater();self.process=None;self.cancel.setEnabled(False);self.profiles.setEnabled(True)
            self.probe_controls(False);self.profile_changed()
            self.review.window.company_box.setEnabled(True);self.review.window.company_save.setEnabled(True)
    def stop(self):
        if not self.process:return
        self.cancel_file.touch();target=self.process;QTimer.singleShot(3000,lambda:target.kill() if self.process is target else None)
        self.test_status.setText('正在取消；已发出的请求可能计费，不会自动重试。')
    def probe_controls(self,busy):
        if hasattr(self, "platform_pane"):
            self.platform_pane.setEnabled(not busy)
        elif self.tabs.widget(0) is not None:
            self.tabs.widget(0).setEnabled(not busy)
        for control in (self.test_profiles,self.test_models,self.model_table,self.test_button,self.apply_model_button):control.setEnabled(not busy)

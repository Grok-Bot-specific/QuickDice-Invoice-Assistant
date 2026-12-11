"""Explicit opt-in settings; secret input is never part of the public configuration."""
import json
from pathlib import Path
from PySide6.QtWidgets import QWidget,QVBoxLayout,QHBoxLayout,QFormLayout,QLabel,QCheckBox,QSpinBox,QLineEdit,QTableWidgetItem,QScrollArea
from .components import ModernLineEdit,ModernComboBox,PrimaryButton,SecondaryButton,ModernTable
from ..vision.config import VisionConfig
from ..vision.credentials import WindowsVault
from ..vision.ledger import VisionLedger


class AiSettings(QWidget):
    def __init__(self,review):
        super().__init__();self.review=review;self.ledger=VisionLedger(review.window.store.path.parent/'vision.sqlite3')
        self.vault=WindowsVault(review.window.store.path.parent.resolve());self.batch_id=None
        outer=QVBoxLayout(self);outer.setContentsMargins(0,0,0,0)
        scroll=QScrollArea();scroll.setWidgetResizable(True);scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        contents=QWidget();scroll.setWidget(contents);outer.addWidget(scroll)
        self.scroll=scroll;layout=QVBoxLayout(contents);form=QFormLayout();form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.provider=ModernComboBox();self.provider.addItem('Google Gemini','gemini');self.provider.addItem('DeepSeek','deepseek');self.provider.setEnabled(False);form.addRow('AI Provider（由验证模型确定）',self.provider)
        self.model=ModernLineEdit('gemini-2.5-flash');form.addRow('默认识别模型（测试后应用）',self.model)
        self.model.setToolTip('文档口径已核对：gemini-2.5-flash / gemini-2.5-flash-lite；尚未实测。其他模型需扩展能力目录后启用。')
        self.model.textEdited.connect(self.invalidate_price)
        self.model.setReadOnly(True)
        self.model.setClearButtonEnabled(False)
        self.model.setToolTip('实际默认模型由配置 Agent 的能力测试与应用流程选择；原有模型配置保留，但不代表已通过测试。')
        self.cloud=QCheckBox('启用云端视觉实验（默认关闭）');form.addRow(self.cloud)
        self.pages=QCheckBox('允许按下方范围传输页面 / 区域');form.addRow(self.pages)
        self.scope_mode=ModernComboBox()
        for label,key in [('仅当前页图片（默认）','current'),('已框选区域图片','region'),('指定页图片','pages'),('指定页原生 PDF（仅已验证 Gemini）','pdf')]:self.scope_mode.addItem(label,key)
        form.addRow('此次传输范围',self.scope_mode);self.selected_pages=ModernLineEdit();self.selected_pages.setPlaceholderText('例如 1,2；留空仅当前页');form.addRow('指定页',self.selected_pages)
        select=SecondaryButton('到工作台框选区域（不发送）');select.clicked.connect(self.select_region);form.addRow(select)
        self.ocr=QCheckBox('同时传输未确认 OCR 辅助文字');form.addRow(self.ocr)
        self.terms=ModernComboBox()
        for label,key in [('未核实服务条款','unknown'),('已核实 Paid Services（非零保留风险）','paid'),('Unpaid Services（真实财务文件不发送）','unpaid')]:self.terms.addItem(label,key)
        form.addRow('所选平台数据处理条件',self.terms)
        self.ack=QCheckBox('我已阅读数据条款，理解服务端处理及保留风险');form.addRow(self.ack)
        self.calls=QSpinBox();self.calls.setRange(1,20);self.calls.setValue(2);form.addRow('单票 HTTP 次数（含 token 预检）',self.calls)
        self.budget=ModernLineEdit('1.00');form.addRow('单批次预算 USD',self.budget)
        self.output=QSpinBox();self.output.setRange(256,32768);self.output.setValue(8192);form.addRow('最大输出 tokens',self.output)
        self.input_rate=ModernLineEdit();self.output_rate=ModernLineEdit()
        form.addRow('输入 USD / 百万 tokens',self.input_rate);form.addRow('输出（含 thinking）USD / 百万 tokens',self.output_rate)
        self.price_date=ModernLineEdit();self.price_date.setPlaceholderText('YYYY-MM-DD（人工核对日期）');form.addRow('价格核对日期',self.price_date)
        self.price_source=ModernLineEdit();self.price_source.setPlaceholderText('https://ai.google.dev/gemini-api/docs/pricing');form.addRow('官方价格来源',self.price_source)
        self.failure=ModernComboBox();self.failure.addItem('暂停待人工检查','pause');self.failure.addItem('保留本地 OCR，停止云端调用','local_only');form.addRow('失败处理',self.failure)
        self.actor=ModernLineEdit();self.actor.setPlaceholderText('真实发票传输授权人（每次确认文件范围）');form.addRow('授权人',self.actor)
        layout.addLayout(form)
        note=QLabel('免费额度随模型、账户与地区变化，不在程序中承诺。免费服务条款提示不要提交敏感/机密信息。费用按用量和已核对单价估算；失败或缺少用量时保留预算占用，不自动重试。')
        note.setWordWrap(True);layout.addWidget(note)
        self.advice=QLabel('本地 OCR 优先；视觉识别由用户单独选择，实验策略不会自动调用。');self.advice.setWordWrap(True);layout.addWidget(self.advice)
        self.credential_controls=QWidget();credentials=QVBoxLayout(self.credential_controls);credentials.setContentsMargins(0,0,0,0)
        row=QHBoxLayout();self.key=ModernLineEdit();self.key.setEchoMode(QLineEdit.EchoMode.Password);self.key.setPlaceholderText('API Key · 仅写入 Windows 凭据管理器')
        save_key=SecondaryButton('保存密钥');save_key.clicked.connect(self.save_key)
        remove_key=SecondaryButton('移除密钥');remove_key.clicked.connect(self.remove_key)
        row.addWidget(self.key,1);row.addWidget(save_key);row.addWidget(remove_key);credentials.addLayout(row)
        self.key_status=QLabel('尚未选择公司');credentials.addWidget(self.key_status);layout.addWidget(self.credential_controls)
        row=QHBoxLayout();save=PrimaryButton('保存 AI 设置');save.clicked.connect(self.save)
        batch=SecondaryButton('新建实验批次');batch.clicked.connect(self.new_batch)
        self.run=SecondaryButton('确认范围并识别当前 PDF');self.run.clicked.connect(review.run_vision)
        row.addWidget(save);row.addWidget(batch);row.addWidget(self.run);layout.addLayout(row)
        self.batch_status=QLabel('没有实验批次；不会自动调用');self.batch_status.setWordWrap(True);layout.addWidget(self.batch_status)
        self.stats=ModernTable(['发票','Model','HTTP 请求','状态','预算占用 USD','估计费用 USD','耗时 s']);layout.addWidget(self.stats)

    def company(self):
        company=self.review.window.company_id
        if company is None:raise ValueError('请先选择公司')
        return str(company)

    def hide_credential_controls(self):self.credential_controls.hide()

    def invalidate_price(self,*_):
        self.input_rate.clear();self.output_rate.clear();self.price_date.clear();self.price_source.clear()

    def read(self):
        c=VisionConfig(provider=self.provider.currentData(),model=self.model.text().strip(),cloud_enabled=self.cloud.isChecked(),allow_pages=self.pages.isChecked(),
            include_ocr=self.ocr.isChecked(),max_calls=self.calls.value(),batch_budget_usd=self.budget.text().strip(),max_output_tokens=self.output.value(),
            input_usd_per_million=self.input_rate.text().strip(),output_usd_per_million=self.output_rate.text().strip(),pricing_model=self.model.text().strip(),
            pricing_checked_on=self.price_date.text().strip(),pricing_source=self.price_source.text().strip(),data_terms_ack=self.ack.isChecked(),
            billing_terms=self.terms.currentData(),failure_policy=self.failure.currentData(),profile=self.ledger.settings(self.company()).profile)
        return c.validate()

    def load(self):
        self.key.clear();self.actor.clear();self.batch_id=None
        if self.review.window.company_id is None:return
        c=self.ledger.settings(self.company())
        self.provider.setCurrentIndex(self.provider.findData(c.provider))
        for control,value in ((self.model,c.model),(self.budget,c.batch_budget_usd),(self.input_rate,c.input_usd_per_million),
            (self.output_rate,c.output_usd_per_million),(self.price_date,c.pricing_checked_on),(self.price_source,c.pricing_source)):control.setText(value)
        for control,value in ((self.cloud,c.cloud_enabled),(self.pages,c.allow_pages),(self.ocr,c.include_ocr),(self.ack,c.data_terms_ack)):control.setChecked(value)
        self.calls.setValue(c.max_calls);self.output.setValue(c.max_output_tokens)
        self.terms.setCurrentIndex(self.terms.findData(c.billing_terms));self.failure.setCurrentIndex(self.failure.findData(c.failure_policy))
        with self.ledger.db() as db:row=db.execute('SELECT id FROM vision_batches WHERE company=? ORDER BY created DESC LIMIT 1',(self.company(),)).fetchone()
        self.batch_id=row['id'] if row else None
        self.refresh()

    def refresh(self):
        self.key_status.setText('安全凭据仅在用户发起授权操作时读取；页面加载不读取密钥。')
        if self.review.window.company_id is None:return
        calls=self.ledger.calls(self.company());self.stats.setRowCount(len(calls))
        for row,c in enumerate(calls):
            quote=json.loads(c.get('config_json') or '{}')
            for col,text in enumerate((Path(c.get('source') or c['sha']).name,quote.get('model','未记录'),c['kind'],c['state'],c['held_usd'],c['cost_estimate_usd'] or '未知 / 非账单',str(round(c['elapsed'],2)) if c['elapsed'] is not None else '—')):
                item=QTableWidgetItem(str(text));item.setToolTip(json.dumps(c,ensure_ascii=False,indent=2));self.stats.setItem(row,col,item)
        self.batch_status.setText(('批次 '+self.batch_id[:12] if self.batch_id else '尚未新建实验批次')+f' · 公司累计 HTTP 请求 {len(calls)}；缓存读取不收费调用。')

    def show_advice(self,document):
        from ..vision.service import route_advice
        result=route_advice(document)
        self.advice.setText('本地优先 · 实验建议：'+('；'.join(result['reasons']) if result['reasons'] else '无额外结构风险提示')+'。仅提供候选建议，不自动调用云端。')

    def save(self):
        try:self.ledger.save(self.company(),self.read());self.review.show_status('AI 设置已保存；旧文件传输授权已失效，下次仍需确认文件范围。');self.refresh()
        except ValueError as exc:self.review.show_status(str(exc))

    def save_key(self):
        try:
            c=self.ledger.settings(self.company());self.vault.put(self.company(),c.profile or c.provider,self.key.text().strip());self.key.clear()
            self.ledger.save(self.company(),self.ledger.settings(self.company()))
            self.refresh();self.review.show_status('密钥仅保存在 Windows 凭据管理器；旧传输授权已撤销。')
        except Exception:self.key.clear();self.review.show_status('密钥未保存，请检查安全凭据存储；未使用明文备用存储。')

    def remove_key(self):
        try:
            c=self.ledger.settings(self.company());self.vault.delete(self.company(),c.profile or c.provider);self.key.clear()
            self.ledger.save(self.company(),self.ledger.settings(self.company()));self.refresh()
        except Exception:self.review.show_status('无法移除 Windows 凭据。')

    def new_batch(self):
        try:self.batch_id=self.ledger.batch(self.company(),self.ledger.settings(self.company()));self.refresh()
        except ValueError as exc:self.review.show_status(str(exc))
    def select_region(self):
        from .navigation import Page
        self.review.cloud_select_only=True;self.scope_mode.setCurrentIndex(self.scope_mode.findData('region'));self.review.window.nav.setCurrentRow(Page.INVOICES);self.review.region_button.setChecked(True);self.review.show_status('框选仅记录待授权范围，不发送云端。')
    def scope(self):
        current=self.review.page_index+1;mode=self.scope_mode.currentData()
        pages=[int(n.strip()) for n in self.selected_pages.text().split(',') if n.strip()] if mode in ('pages','pdf') and self.selected_pages.text().strip() else [current]
        region={}
        if mode=='region':region[str(current)]=[float(n.strip()) for n in self.review.region_box.text().split(',')]
        return dict(pages=pages,regions=region,input_type='pdf' if mode=='pdf' else 'images')

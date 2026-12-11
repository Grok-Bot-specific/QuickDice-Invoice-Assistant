"""Non-secret per-model parameters; a saved ID is never evidence of capability."""
from datetime import date
from PySide6.QtWidgets import QWidget,QVBoxLayout,QHBoxLayout,QGridLayout,QLabel,QSpinBox,QDoubleSpinBox,QCheckBox
from .components import ModernLineEdit,SecondaryButton
from ..vision.config import money

class ModelParameters(QWidget):
    def __init__(self,center):
        super().__init__();self.center=center;l=QVBoxLayout(self);l.setContentsMargins(0,0,0,0)
        l.addWidget(QLabel('输出上限 · 保存后生效，不代表模型已验证'))
        self.model=ModernLineEdit();self.model.setPlaceholderText('参数所属模型 ID（不代表可访问）');l.addWidget(self.model)
        grid=QGridLayout();self.output=QSpinBox();self.output.setRange(256,32768);self.output.setValue(8192);self.input_rate=ModernLineEdit();self.output_rate=ModernLineEdit()
        for col,(label,control) in enumerate([('输出上限 Tokens',self.output),('输入 USD/百万',self.input_rate),('输出 USD/百万',self.output_rate)]):
            caption=QLabel(label);caption.setToolTip('最大输出 Tokens 数量上限' if col==0 else ('输入' if col==1 else '输出')+' Tokens 单价，USD / 百万 Tokens')
            if col == 0:
                grid.addWidget(caption, 0, col)
                grid.addWidget(control, 1, col)
                grid.setColumnStretch(col, 1)
            else:
                caption.hide()
                control.hide()
        l.addLayout(grid);row=QHBoxLayout();self.temperature=QDoubleSpinBox();self.penalty=QDoubleSpinBox()
        self.temperature.setEnabled(False);self.temperature.setToolTip('现有适配固定 temperature=0，未开放可调参数')
        self.penalty.setEnabled(False);self.penalty.setToolTip('当前适配未实现惩罚参数，不发送该字段')
        self.temperature.setFixedWidth(68);self.penalty.setFixedWidth(68);row.setSpacing(6)
        for widget in (self.temperature, self.penalty):
            widget.hide()
        self.ack=QCheckBox('');self.ack.hide()
        save=SecondaryButton('保存模型参数');save.clicked.connect(self.save);l.addWidget(save)
    def key(self,model):return 'model-params:'+self.center.selected()+':'+model
    def current(self,model):
        w=self.center.review.window
        return w.ui_state.get(self.key(model),w.company_id) if hasattr(w,'ui_state') and w.company_id is not None else None
    def load(self,model=None):
        c=self.center
        if c.review.window.company_id is None:return
        if c.store.profile(c.company(),c.selected())['kind'] not in ('gemini','deepseek'):
            self.model.clear();self.input_rate.clear();self.output_rate.clear();self.ack.setChecked(False);self.setEnabled(False);return
        model=model or (c.review.ai_settings.ledger.settings(c.company()).model if c.store.profile(c.company(),c.selected())['kind']=='gemini' else '')
        self.model.setText(model);data=self.current(model) or {};self.output.setValue(data.get('output',8192));self.input_rate.setText(data.get('input',''));self.output_rate.setText(data.get('output_rate',''));self.ack.setChecked(data.get('pricing_checked',False));self.setEnabled(True)
    def save(self):
        c=self.center
        try:
            import re
            model=self.model.text().strip()
            if not re.fullmatch(r'[A-Za-z0-9._-]{1,120}',model) or model.startswith(('sk-','AIza')):raise ValueError('请输入准确模型 ID，不得输入密钥')
            data=dict(output=self.output.value(),input=self.input_rate.text().strip(),output_rate=self.output_rate.text().strip(),pricing_checked=self.ack.isChecked(),checked_on=date.today().isoformat())
            for key in ('input','output_rate'):
                if data[key] and money(data[key])<=0:raise ValueError('单价须为正数，未核实可留空，不默认免费')
            if data['pricing_checked'] and (not data['input'] or not data['output_rate']):raise ValueError('确认单价前需填写输入与输出价格')
            c.review.window.ui_state.put(self.key(model),data,c.review.window.company_id)
            settings=c.review.ai_settings
            current=settings.ledger.settings(c.company())
            if (current.profile or current.provider)==c.selected() and current.model==model:
                from dataclasses import replace
                config=replace(settings.ledger.settings(c.company()),max_output_tokens=data['output'])
                if data['pricing_checked']:config=replace(config,input_usd_per_million=data['input'],output_usd_per_million=data['output_rate'],pricing_model=model,pricing_checked_on=data['checked_on'],pricing_source='https://ai.google.dev/gemini-api/docs/pricing' if current.provider=='gemini' else 'https://api-docs.deepseek.com/quick_start/pricing/')
                settings.ledger.save(c.company(),config);settings.load()
            c.review.window.toast.notify('模型参数已保存，未执行 API 调用')
        except ValueError as exc:c.review.window._error(str(exc))

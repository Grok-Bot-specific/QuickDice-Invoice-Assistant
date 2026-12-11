"""Explicit Code choice without mutating original OCR values or evidence."""
from PySide6.QtWidgets import QDialog,QVBoxLayout,QFormLayout,QLabel,QDialogButtonBox,QCheckBox
from .components import ModernLineEdit,ModernComboBox

class CodeReviewDialog(QDialog):
    def __init__(self,row,parent=None):
        super().__init__(parent);self.setWindowTitle('核对商品 Code 来源');self.resize(540,390);self.row=row
        layout=QVBoxLayout(self);notice=QLabel('请对照原始 PDF。此操作只保存 Code 采用决定，不覆盖 OCR，也不确认整张发票。');notice.setWordWrap(True);layout.addWidget(notice)
        form=QFormLayout();layout.addLayout(form)
        self.mode=ModernComboBox()
        for label,key in [('选择票面候选','printed'),('确认票面无 Code，使用分组规则','absent'),('人工填写最终 Code','manual')]:self.mode.addItem(label,key)
        self.candidates=ModernComboBox();field=row.get('code_context') or {};values=[]
        for value in [row['values'].get('item_code')]+field.get('candidates',[])+[c.get('value') for c in field.get('candidate_records',[])]:
            if isinstance(value,str) and value.strip() and value not in values:values.append(value)
        self.candidates.addItems(values);self.manual=ModernLineEdit();self.override=QCheckBox('原候选为误读；经对照原图确认票面没有 Code')
        self.reason=ModernLineEdit();self.reviewer=ModernLineEdit()
        for label,widget in [('采用方式',self.mode),('保留的票面候选',self.candidates),('人工 Code（保持原样）',self.manual),('核对理由',self.reason),('核对人',self.reviewer)]:form.addRow(label,widget)
        layout.addWidget(self.override);self.error=QLabel();self.error.setWordWrap(True);layout.addWidget(self.error)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel);buttons.accepted.connect(self.validate);buttons.rejected.connect(self.reject);layout.addWidget(buttons)
        choice=row.get('code_choice') or {};self.mode.setCurrentIndex(max(0,self.mode.findData(choice.get('mode','printed'))));self.manual.setText(choice.get('value','') if choice.get('mode')=='manual' else '');self.override.setChecked(choice.get('override_present',False))
        self.mode.currentIndexChanged.connect(self.sync);self.sync()
    def sync(self):
        mode=self.mode.currentData();self.candidates.setEnabled(mode=='printed');self.manual.setEnabled(mode=='manual');self.override.setVisible(mode=='absent')
    def decision(self):
        from datetime import datetime,timezone
        return dict(mode=self.mode.currentData(),value=self.manual.text() if self.mode.currentData()=='manual' else self.candidates.currentText(),override_present=self.override.isChecked(),reason=self.reason.text().strip(),reviewer=self.reviewer.text().strip(),time=datetime.now(timezone.utc).isoformat())
    def validate(self):
        from ..code_resolution import resolve
        try:resolve(dict(self.row,code_choice=self.decision()))
        except ValueError as exc:self.error.setText(str(exc));return
        self.accept()

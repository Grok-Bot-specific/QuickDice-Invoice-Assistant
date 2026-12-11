"""Readable financial diagnostics; raw JSON is an optional technical detail."""
import json
from PySide6.QtCore import Qt,Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QWidget,QVBoxLayout,QTableWidgetItem,QCheckBox,QPlainTextEdit,QLabel
from .components import ModernTable


class FinancialDiagnostics(QWidget):
    evidenceSelected=Signal(object)
    def __init__(self):
        super().__init__();layout=QVBoxLayout(self)
        note=QLabel('只读检查：不补差，不修改票面金额；算术一致也不代表已人工确认。');note.setWordWrap(True);layout.addWidget(note)
        self.show_all=QCheckBox('同时查看一致的检查');layout.addWidget(self.show_all)
        self.show_all.toggled.connect(lambda _:self.render_checks())
        self.table=ModernTable(['检查项目','票面候选','只读计算参考','差异','审核状态'])
        self.table.setWordWrap(True);self.table.setTextElideMode(Qt.TextElideMode.ElideNone)
        for i,w in enumerate((260,120,135,90,145)):self.table.setColumnWidth(i,w)
        self.table.itemSelectionChanged.connect(self.select);layout.addWidget(self.table,1)
        self.toggle=QCheckBox('技术详情 · 原始 JSON');layout.addWidget(self.toggle)
        self.details=QPlainTextEdit();self.details.setReadOnly(True);self.details.hide()
        self.toggle.toggled.connect(self.details.setVisible);layout.addWidget(self.details,1);self.checks=[];self.all_checks=[]

    def set_checks(self,checks,issues=None,filename=None):
        self.all_checks=checks
        self.details.setPlainText(json.dumps(dict(checks=checks,issues=issues,filename_candidates=filename),ensure_ascii=False,indent=2))
        self.render_checks()

    def render_checks(self):
        self.checks=[c for c in self.all_checks if self.show_all.isChecked() or c['status']!='consistent']
        self.table.setRowCount(len(self.checks))
        states={'consistent':'一致 · 待核实','suspicious':'差异 · 待核实','unresolved':'缺失 / 待核实'}
        for row,c in enumerate(self.checks):
            for col,text in enumerate((c['label'],c.get('observed'),c.get('calculated'),c.get('difference'),states.get(c['status'],'待核实'))):
                item=QTableWidgetItem('—' if text is None else str(text));item.setToolTip(json.dumps(c,ensure_ascii=False,indent=2))
                if c['status']!='consistent':item.setForeground(QColor('#B54708' if c.get('severity')=='information' else '#B42318'))
                self.table.setItem(row,col,item)
        self.table.resizeRowsToContents()

    def select(self):
        row=self.table.currentRow()
        if 0<=row<len(self.checks):
            check=self.checks[row]
            self.evidenceSelected.emit(dict(evidence=check.get('evidence',[]),value=check.get('observed'),source='readonly_financial_diagnostic',
                calculation_reference=check.get('calculated'),difference=check.get('difference')))

    def clear(self):self.all_checks=[];self.checks=[];self.table.setRowCount(0);self.details.clear()
    def toPlainText(self):return self.details.toPlainText()
    def setPlainText(self,text):self.details.setPlainText(text)
    def moveCursor(self,*args):self.details.moveCursor(*args)

    def resizeEvent(self,event):
        super().resizeEvent(event)
        width=max(250,self.table.viewport().width())
        for col,ratio in enumerate((.36,.17,.19,.12,.16)):self.table.setColumnWidth(col,int(width*ratio))
        self.table.resizeRowsToContents()

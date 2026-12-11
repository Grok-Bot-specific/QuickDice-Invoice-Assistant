import json
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QWidget,QVBoxLayout,QLabel,QTableWidgetItem,QStackedWidget,QPlainTextEdit,QCheckBox,QHeaderView
from .components import ModernComboBox,ModernTable
from ..ocr.schema import BASIC_FIELDS,ITEM_FIELDS


class VisionCandidates(QWidget):
    def __init__(self,review):
        super().__init__();self.review=review;self.data=None
        layout=QVBoxLayout(self);self.status=QLabel('尚未调用真实视觉模型；没有模型准确率或费用实测。');self.status.setWordWrap(True);layout.addWidget(self.status)
        self.selector=ModernComboBox();self.selector.addItems(['视觉 AI 基础字段','视觉 AI 商品明细','用量与来源详情']);layout.addWidget(self.selector)
        self.stack=QStackedWidget();layout.addWidget(self.stack,1);self.selector.currentIndexChanged.connect(self.stack.setCurrentIndex)
        self.fields=ModernTable(['字段','AI 候选','证据页','状态']);self.fields.setWordWrap(True);self.fields.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.items=ModernTable(list(ITEM_FIELDS));self.items.setWordWrap(True);self.items.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.receipt=QPlainTextEdit();self.receipt.setReadOnly(True)
        for widget in (self.fields,self.items,self.receipt):self.stack.addWidget(widget)
        self.fields.itemSelectionChanged.connect(self.field_selected);self.items.itemSelectionChanged.connect(self.item_selected)

    def load(self,data):
        self.data=data;self.fields.setRowCount(len(BASIC_FIELDS));self.items.setRowCount(len(data['items']))
        for row,key in enumerate(BASIC_FIELDS):
            f=data['fields'][key]
            for col,text in enumerate((key,f['value'] or '—',str(f.get('page') or '—'),'AI 区域候选 · 待核实' if f.get('evidence') else '缺少定位 · 待核实')):self.fields.setItem(row,col,QTableWidgetItem(text))
        for row,line in enumerate(data['items']):
            for col,key in enumerate(ITEM_FIELDS):
                cell=QTableWidgetItem(line[key]['value'] or '');cell.setToolTip(json.dumps(line[key],ensure_ascii=False,indent=2));self.items.setItem(row,col,cell)
        self.fields.resizeRowsToContents();self.items.resizeRowsToContents()
        self.status.setText(f"{data['provider']} / {data['model']} · {len(data['items'])} 个未确认商品候选 · 估计费用 USD {data.get('estimated_cost_usd') or '未知'}（非账单）")
        self.receipt.setPlainText(json.dumps({k:v for k,v in data.items() if k not in ('fields','items')},ensure_ascii=False,indent=2))

    def clear(self):self.data=None;self.fields.setRowCount(0);self.items.setRowCount(0);self.receipt.clear();self.status.setText('尚无当前发票的真实视觉结果；未评估。')
    def field_selected(self):
        row=self.fields.currentRow()
        if self.data and row>=0:self.review.show_evidence(self.data['fields'][BASIC_FIELDS[row]])
    def item_selected(self):
        row,col=self.items.currentRow(),self.items.currentColumn()
        if self.data and row>=0 and col>=0:self.review.show_evidence(self.data['items'][row][ITEM_FIELDS[col]])


class DifferenceReview(QWidget):
    def __init__(self,review):
        super().__init__();self.review=review;self.rows=[]
        layout=QVBoxLayout(self);self.status=QLabel('只有已逐项人工核实的字段参与评估；模型一致不等于原件正确。');self.status.setWordWrap(True);layout.addWidget(self.status)
        self.table=ModernTable(['字段 / 商品','本地 OCR','Gemini 候选','DeepSeek 候选','人工核实 / 修正','状态']);self.table.setWordWrap(True)
        self.setMinimumHeight(420)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().sectionResized.connect(lambda *_:self.table.resizeRowsToContents())
        self.table.setTextElideMode(Qt.TextElideMode.ElideNone);self.table.itemSelectionChanged.connect(self.select);layout.addWidget(self.table,1)
        self.show_all=QCheckBox('显示所有字段和技术候选');layout.addWidget(self.show_all);self.show_all.toggled.connect(self.render_rows)
        toggle=QCheckBox('技术详情 · 对照指标 JSON');layout.addWidget(toggle)
        self.details=QPlainTextEdit();self.details.setReadOnly(True);self.details.hide();toggle.toggled.connect(self.details.setVisible);layout.addWidget(self.details,1)

    def load(self,document,vision,truth):
        from ..vision.evaluation import compare
        scope=(document['company_id'],document['sha256'])
        if getattr(self,'scope',None)!=scope:self.providers={};self.scope=scope
        self.providers[vision['provider']]=vision
        from .compare_candidates import rows
        manual={}
        if self.review.repository:
            from ..ocr.provenance import correction_overlay
            manual,_=correction_overlay(self.review.repository.corrections(document['company_id'],document['sha256']),document,self.review.revision)
        self.all_rows=rows(document,self.providers,truth or {},manual);self.render_rows()
        metrics={p:(compare(document,v,truth) if truth and truth.get('sha256')==document['sha256'] and not v.get('simulated') else dict(assessed=False,accuracy=None,reason='缺少对应人工标准答案或仅为模拟响应')) for p,v in self.providers.items()};self.details.setPlainText(json.dumps(metrics,ensure_ascii=False,indent=2))
        self.status.setText(('含模拟响应 · ' if any(v.get('simulated') for v in self.providers.values()) else '')+'独立候选仅供人工核对，不自动采用。商品关联均为候选，缺少可核实位置时请查看原件。 '+ ' / '.join(f"{p}: {v['model']}" for p,v in self.providers.items()))

    def render_rows(self):
        all_rows=getattr(self,'all_rows',[])
        if self.show_all.isChecked():self.rows=all_rows
        else:
            self.rows=[];unmatched=set()
            for record in all_rows:
                if '未关联商品' in record['label']:
                    group=record['label'].split(' / ')[0]
                    if group in unmatched:continue
                    unmatched.add(group)
                    # A single business issue represents the unassociated line; all cells remain available in detailed mode.
                    record=dict(record,label=group,state='商品行关联不明确 · 查看全部字段及原件')
                    self.rows.append(record)
                elif record.get('category')=='conflict':self.rows.append(record)
                elif record.get('category')=='missing' and record['label'] in ('supplier_invoice_no','invoice_date','supplier_name','invoice_total') and any(c.get('value') is not None for c in record['cells']):self.rows.append(record)
        self.table.setRowCount(len(self.rows))
        for row,record in enumerate(self.rows):
            values=[record['label'],*[c.get('value') for c in record['cells']],record['human'],record['state']]
            for col,value in enumerate(values):
                cell=QTableWidgetItem(str(value) if value is not None else '—');cell.setToolTip(str(value))
                if '差异' in record['state']:cell.setForeground(QColor('#B42318'))
                self.table.setItem(row,col,cell)
        self.table.resizeRowsToContents()

    def select(self):
        row=self.table.currentRow()
        if 0<=row<len(self.rows):self.review.show_evidence(self.rows[row]['cells'][max(0,min(2,self.table.currentColumn()-1))] or {'value':None,'evidence':[]})
    def clear(self):self.rows=[];self.all_rows=[];self.providers={};self.scope=None;self.table.setRowCount(0);self.details.clear()

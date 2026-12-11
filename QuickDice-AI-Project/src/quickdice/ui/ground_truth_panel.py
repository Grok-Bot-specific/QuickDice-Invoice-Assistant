"""Explicit human confirmation workspace; never feeds answers to OCR."""
import json
from pathlib import Path
from PySide6.QtCore import Qt,Signal
from PySide6.QtWidgets import QWidget,QVBoxLayout,QHBoxLayout,QLabel,QTableWidgetItem,QSpinBox,QCheckBox
from .components import ModernLineEdit,ModernComboBox,ModernTable,PrimaryButton,SecondaryButton
from ..ocr.ground_truth import candidate_workspace,save_workspace,now,ITEM_LABELS
from ..ocr.provenance import audit_confirmations,confirmation_valid
from ..scanner import PROJECT_ROOT


class GroundTruthPanel(QWidget):
    evidenceSelected=Signal(object)
    locationRequested=Signal()
    feedback=Signal(str)
    def __init__(self):
        super().__init__();self.dirty=False;self.building=False;self.data=None;self.path=None;self.confirm_actions=set();self.row_unconfirm_actions=set();self.last_mode=0;self.display_mode=0
        layout=QVBoxLayout(self);layout.setContentsMargins(0,0,0,0)
        caption=QLabel('标准答案独立于人工修正。候选需对照 PDF，逐项勾选确认；未确认项不计算准确率。');caption.setWordWrap(True);layout.addWidget(caption)
        self.reviewer=ModernLineEdit();self.reviewer.setPlaceholderText('确认者姓名（新增确认时必填）');layout.addWidget(self.reviewer)
        self.reason=ModernLineEdit();self.reason.setPlaceholderText('修改标准值时填写原因；确认不会修改 OCR 原始值');layout.addWidget(self.reason)
        row=QHBoxLayout();self.mode=ModernComboBox();self.mode.addItems(['基础字段标准答案','逐字段商品标准答案','商品行位置与检出核对','按商品行审核（空值为原件未提供）']);row.addWidget(self.mode,1)
        self.count=QSpinBox();self.count.setRange(0,10000);row.addWidget(QLabel('票面行数'));row.addWidget(self.count)
        self.count_confirmed=QCheckBox('已核对');row.addWidget(self.count_confirmed);layout.addLayout(row)
        self.confirm_row_button=SecondaryButton('确认所选商品行（含空字段原件未提供）');self.confirm_row_button.clicked.connect(self.confirm_selected_row)
        layout.addWidget(self.confirm_row_button);self.confirm_row_button.hide()
        self.table=ModernTable(['字段 / 商品行','标准值候选','OCR 摘录 / 人工核对原文','页','原件确认'],editable=True)
        self.table.setWordWrap(True);self.table.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.table.setColumnWidth(0,130);self.table.setColumnWidth(1,160);self.table.setColumnWidth(2,160);self.table.setColumnWidth(3,45);self.table.setColumnWidth(4,60)
        self.table.itemChanged.connect(self.edited);self.table.itemSelectionChanged.connect(self.highlight)
        layout.addWidget(self.table,1)
        row=QHBoxLayout();save=PrimaryButton('保存标准答案确认');save.clicked.connect(self.save);row.addWidget(save)
        locate=SecondaryButton('框选当前项原图位置');locate.clicked.connect(self.request_location);row.addWidget(locate)
        discard=SecondaryButton('放弃未保存标注');discard.clicked.connect(self.discard);row.addWidget(discard);layout.addLayout(row)
        self.mode.currentIndexChanged.connect(self.switch)
        self.count.valueChanged.connect(self.count_edited);self.count_confirmed.toggled.connect(self.mark_dirty)

    def load(self,document,result_path):
        self.document=document;self.building=True
        materials=PROJECT_ROOT/'docs/acceptance-faithful/annotations'/(document['sha256']+'.json')
        if not materials.exists():materials=PROJECT_ROOT/'docs/phase2a1/annotations'/(document['sha256']+'.json')
        local=Path(result_path).parent/'ground-truth.json'
        self.path=local if local.exists() or not materials.exists() else materials
        self.data=json.loads(self.path.read_text('utf-8')) if self.path.exists() else candidate_workspace(document)
        if self.data['sha256']!=document['sha256']:raise ValueError('标准答案与 PDF 哈希不匹配')
        self.data=audit_confirmations(self.data,document)
        fresh=candidate_workspace(document)
        for i,item in enumerate(self.data['items']):
            for key in ITEM_LABELS:
                if key not in item:
                    same=i<len(fresh['items']) and item.get('description',{}).get('value')==fresh['items'][i]['description'].get('value')
                    item[key]=fresh['items'][i][key] if same else dict(value=None,confirmed=False,page=None,evidence=[],original_value='')
        for key,cell in self.data['fields'].items():
            if cell.get('edited_by_user') or cell.get('confirmation_source')=='human_annotation_ui':continue
            candidate=fresh['fields'].get(key,{})
            if cell.get('value')==candidate.get('value') and candidate.get('evidence'):
                for name in ('original_value','page','evidence','source_status','ocr_raw_value'):cell[name]=candidate.get(name)
        self.count.setValue(self.data['row_count']['value']);self.count_confirmed.setChecked(self.data['row_count'].get('confirmed',False))
        self.building=False;self.dirty=False;self.confirm_actions.clear();self.row_unconfirm_actions.clear();self.populate()

    def cells(self):
        if self.mode.currentIndex()==0:return [(key,cell) for key,cell in self.data['fields'].items()]
        if self.mode.currentIndex()==2:return [(f'商品 {i+1} · 行位置',item['__row__']) for i,item in enumerate(self.data['items']) if '__row__' in item]
        if self.mode.currentIndex()==3:return [(f'商品 {i+1}',item.get('__row__',{})) for i,item in enumerate(self.data['items'])]
        return [(f'商品 {i+1} · {key}',cell) for i,item in enumerate(self.data['items']) for key,cell in item.items() if key in ITEM_LABELS]

    def populate(self):
        if not self.data:return
        self.display_mode=self.mode.currentIndex()
        self.confirm_row_button.setVisible(self.display_mode==3)
        if self.display_mode==3:self.populate_rows();return
        self.table.setColumnCount(5);self.table.setHorizontalHeaderLabels(['字段 / 商品行','标准值候选','OCR 摘录 / 人工核对原文','页','原件确认'])
        self.building=True;self.rows=self.cells();self.table.setRowCount(len(self.rows))
        for row,(key,cell) in enumerate(self.rows):
            for col,value in enumerate([key,cell.get('value') or '',cell.get('original_value') or '',str(cell.get('page') or ''),'']):
                item=QTableWidgetItem(value)
                if col==0:item.setFlags(item.flags()&~Qt.ItemFlag.ItemIsEditable)
                if col==4:
                    item.setFlags((item.flags()|Qt.ItemFlag.ItemIsUserCheckable)&~Qt.ItemFlag.ItemIsEditable)
                    item.setCheckState(Qt.CheckState.Checked if cell.get('confirmed') else Qt.CheckState.Unchecked)
                item.setToolTip(json.dumps(cell,ensure_ascii=False,indent=2));self.table.setItem(row,col,item)
        self.table.resizeRowsToContents();self.building=False

    def edited(self,item):
        if self.building or not self.data:return
        self.dirty=True
        if self.display_mode==3:
            last=self.table.columnCount()-1
            if item.column()==last and item.checkState()==Qt.CheckState.Checked:self.confirm_actions.add(item.row())
            elif item.column()==last:self.row_unconfirm_actions.add(item.row())
            elif 0<item.column()<last-1:
                self.building=True;self.table.item(item.row(),last).setCheckState(Qt.CheckState.Unchecked);self.building=False
            return
        if item.column()==4 and item.checkState()==Qt.CheckState.Checked:self.confirm_actions.add(item.row())
        if item.column() in (1,2,3):
            self.building=True;self.table.item(item.row(),4).setCheckState(Qt.CheckState.Unchecked);self.building=False

    def mark_dirty(self,*_):
        if not self.building:self.dirty=True

    def count_edited(self,*_):
        if not self.building:
            self.count_confirmed.setChecked(False);self.dirty=True

    def collect(self):
        if not self.data:return
        if self.display_mode==3:self.collect_rows();return
        for row,(key,cell) in enumerate(self.rows):
            value=self.table.item(row,1).text().strip() or None
            original=self.table.item(row,2).text()
            page_text=self.table.item(row,3).text().strip();page=int(page_text) if page_text else None
            confirmed=self.table.item(row,4).checkState()==Qt.CheckState.Checked
            changed=value!=cell.get('value') or original!=cell.get('original_value') or page!=cell.get('page') or confirmed!=cell.get('confirmed',False) or row in self.confirm_actions
            if confirmed and changed:
                if not self.reviewer.text().strip():raise ValueError('新增确认必须填写确认者姓名')
                if page is None or not 1<=page<=len(self.document['pages']):raise ValueError('已确认字段必须填写有效来源页码')
                if value is None and any(k in key for k in ('supplier_invoice_no','invoice_date','invoice_total','quantity','unit_price')):raise ValueError('关键字段不能以空值确认')
                if value!=cell.get('value') and not self.reason.text().strip():raise ValueError('修改标准值必须填写原因')
                proof=dict(cell,value=value,page=page,confirmed=True,reviewer=self.reviewer.text().strip(),confirmed_at=now(),
                    confirmation_source='human_annotation_ui',page_confirmed=True,source_sha256=self.document['sha256'])
                if not confirmation_valid(proof,self.document):raise ValueError('缺少对应页的 PDF 证据区域，请先定位原图区域；不能只填页码确认')
                cell.update(reviewer=self.reviewer.text().strip(),confirmed_at=proof['confirmed_at'],confirmation_source='human_annotation_ui',page_confirmed=True,
                    source_sha256=self.document['sha256'],pdf_verified_value=value,human_confirmed_value=value,confirmation_scope='用户在工作区确认值、原始文字和原图来源区域')
            if changed:
                cell.setdefault('edit_history',[]).append(dict(before=cell.get('value'),after=value,before_original=cell.get('original_value'),after_original=original,
                    reason=self.reason.text().strip() or '对照 PDF 核对来源及确认状态',time=now(),reviewer=self.reviewer.text().strip()))
                if value!=cell.get('value') or original!=cell.get('original_value') or page!=cell.get('page'):cell['edited_by_user']=True
                cell.update(value=value,original_value=original,page=page,confirmed=confirmed)
                if not confirmed:cell.update(reviewer='',confirmed_at=None)
        self.confirm_actions.clear()

    def switch(self,*_):
        # Commit currently displayed candidate edits to memory, not to confirmation storage.
        if not self.data:return
        try:self.collect();self.last_mode=self.mode.currentIndex();self.populate()
        except Exception as exc:
            self.mode.blockSignals(True);self.mode.setCurrentIndex(self.last_mode);self.mode.blockSignals(False)
            self.feedback.emit(str(exc))

    def save(self):
        if not self.data:return
        try:
            self.collect()
            count=self.data['row_count'];confirmed=self.count_confirmed.isChecked()
            if self.count.value()!=count['value'] or confirmed!=count.get('confirmed',False):
                if confirmed and not self.reviewer.text().strip():raise ValueError('确认商品行数必须填写确认者姓名')
                count.update(value=self.count.value(),confirmed=confirmed,reviewer=self.reviewer.text().strip() if confirmed else '',confirmed_at=now() if confirmed else None)
            self.data['items_confirmed']=bool(self.data['items']) and all(c.get('confirmed') for item in self.data['items'] for c in item.values())
            self.data['confirmed']=all(c.get('confirmed') for c in self.data['fields'].values()) and self.data['items_confirmed'] and count.get('confirmed',False)
            self.data['reviewer']=self.reviewer.text().strip() or self.data.get('reviewer','')
            save_workspace(self.path,self.data);self.dirty=False
            self.feedback.emit('标准答案已保存；仅明确确认的范围参与评估，历史版本已保留。')
        except Exception as exc:self.feedback.emit(str(exc))

    def discard(self):
        if self.data:
            self.dirty=False;self.load(self.document,self.path.parent/'invoice-2a1.json')

    def highlight(self):
        row=self.table.currentRow()
        if self.data and 0<=row<len(self.rows):self.evidenceSelected.emit(self.rows[row][1].get('evidence',[]))

    def request_location(self):
        if self.data and self.table.currentRow()>=0:self.locationRequested.emit()
        else:self.feedback.emit('请先选择需要定位的字段或商品行')

    def bind_region(self,page,box):
        row=self.table.currentRow()
        if not self.data or row<0:return
        self.collect()
        cell=self.cells()[row][1]
        cell.update(bbox=list(box),page=page,confirmed=False,source_status='pdf_image_location',page_confirmed=False)
        self.dirty=True;self.populate();self.table.selectRow(row)
        self.feedback.emit('原图区域已关联；请对照该区域核对数值，再逐项确认。')

    def populate_rows(self):
        self.building=True;self.rows=self.cells()
        headers=['商品行',*ITEM_LABELS,'页','已逐项核对整行（含空值）']
        self.table.setColumnCount(len(headers));self.table.setHorizontalHeaderLabels(headers);self.table.setRowCount(len(self.data['items']))
        for row,item in enumerate(self.data['items']):
            values=[str(row+1),*[str(item[k].get('value') or '') for k in ITEM_LABELS],str(item.get('__row__',{}).get('page') or ''),'']
            for col,text in enumerate(values):
                cell=QTableWidgetItem(text);cell.setToolTip(json.dumps(item,ensure_ascii=False,indent=2))
                if col in (0,len(headers)-2):cell.setFlags(cell.flags()&~Qt.ItemFlag.ItemIsEditable)
                if col==len(headers)-1:
                    cell.setFlags((cell.flags()|Qt.ItemFlag.ItemIsUserCheckable)&~Qt.ItemFlag.ItemIsEditable)
                    cell.setCheckState(Qt.CheckState.Checked if all(item[k].get('confirmed') for k in (*ITEM_LABELS,'__row__')) else Qt.CheckState.Unchecked)
                self.table.setItem(row,col,cell)
        self.table.setColumnWidth(0,65)
        for col in range(1,len(headers)):self.table.setColumnWidth(col,230 if col in (1,len(headers)-1) else 115)
        self.table.resizeRowsToContents();self.building=False

    def collect_rows(self):
        from copy import deepcopy
        from ..vision.annotation import confirm_row
        pending=deepcopy(self.data);last=self.table.columnCount()-1
        for row in range(len(pending['items'])):
            item=pending['items'][row]
            updates={key:self.table.item(row,col+1).text().strip() or None for col,key in enumerate(ITEM_LABELS)}
            checked=self.table.item(row,last).checkState()==Qt.CheckState.Checked
            changed=any(updates[k]!=item[k].get('value') for k in ITEM_LABELS)
            if checked and (changed or row in self.confirm_actions):
                pending=confirm_row(pending,row,self.document,self.reviewer.text(),updates,self.reason.text())
            elif changed:
                if not self.reason.text().strip():raise ValueError('修改商品值必须填写原因')
                for key,value in updates.items():
                    cell=item[key]
                    if cell.get('value')!=value:
                        cell.setdefault('edit_history',[]).append(dict(before=cell.get('value'),after=value,reason=self.reason.text(),time=now()))
                        cell.update(value=value,confirmed=False,edited_by_user=True)
            elif not checked and row in self.row_unconfirm_actions:
                for cell in item.values():cell['confirmed']=False
        self.data=pending;self.confirm_actions.clear();self.row_unconfirm_actions.clear()

    def confirm_selected_row(self):
        row=self.table.currentRow()
        if self.display_mode!=3 or row<0:self.feedback.emit('请先选择商品行');return
        self.table.item(row,self.table.columnCount()-1).setCheckState(Qt.CheckState.Checked)
        try:self.collect_rows();self.dirty=True;self.populate();self.table.selectRow(row);self.feedback.emit('本行确认已暂存；请保存标准答案以保留审核记录。')
        except Exception as exc:self.feedback.emit(str(exc))

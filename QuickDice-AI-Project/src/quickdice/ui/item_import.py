"""ERP-only row plan. Original OCR table, candidates and manual audit remain intact."""
from datetime import datetime,timezone
from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget,QVBoxLayout,QHBoxLayout,QLabel,QMenu,QInputDialog,QTableWidgetItem,QHeaderView,QAbstractItemView,QDialog,QDialogButtonBox,QPlainTextEdit
from .components import ModernTable,ModernComboBox,SecondaryButton,ModernDialog
from ..review_export import signature,is_item,make_item,preview_codes,export_review
from ..code_resolution import code_signature,resolve
from copy import deepcopy


class ItemImportPanel(QWidget):
    def __init__(self,review):
        super().__init__();self.review=review;self.scope=None;self.plan={};self.row_ids=[];self.source_rows={};self.updating=False;self.issues=[]
        layout=QVBoxLayout(self);layout.setContentsMargins(0,0,0,0);row=QHBoxLayout()
        self.group=ModernComboBox();self.group.setMinimumWidth(0);row.addWidget(self.group,1)
        self.actions=SecondaryButton('商品行操作');menu=QMenu(self.actions)
        for text,callback in [('应用分组到所选行',self.assign),('核对 / 选择 Code 来源',self.choose_code),('核对所选行',self.confirm),('上移',lambda:self.move(-1)),('下移',lambda:self.move(1)),('从导出列表移除',self.remove),('恢复全部候选',self.restore),('预览 Excel',self.preflight),('导出 Dry Run Excel',self.export)]:
            action=menu.addAction(text);action.triggered.connect(callback)
        self.actions.setMenu(menu);row.addWidget(self.actions);layout.addLayout(row)
        self.hint=QLabel('SlNo / Code 为 ERP 预览；未核对不可导出，预览不占号。');self.hint.setWordWrap(True);layout.addWidget(self.hint)
        self.table=ModernTable(['SlNo','Code / GSCode','Description','Quantity','Unit Price','UoM'],editable=True);self.table.setWordWrap(True)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.itemChanged.connect(self.edit);self.table.itemSelectionChanged.connect(self.locate);self.table.cellDoubleClicked.connect(lambda _row,col:self.choose_code() if col==1 else None);layout.addWidget(self.table,1)
        self.table.horizontalHeader().setStretchLastSection(False)
        for c in range(6):self.table.horizontalHeader().setSectionResizeMode(c,QHeaderView.ResizeMode.Interactive)
        self.table.viewport().installEventFilter(self)
    def eventFilter(self,obj,event):
        from PySide6.QtCore import QEvent
        if event.type()==QEvent.Type.Resize:self.fit()
        return super().eventFilter(obj,event)
    def fit(self):
        width=max(280,self.table.viewport().width()-2)
        sizes=[int(width*ratio) for ratio in (.08,.20,.33,.12,.16,.11)]
        code_width=max((self.table.fontMetrics().horizontalAdvance(self.table.item(row,1).text().splitlines()[0])+22 for row in range(self.table.rowCount()) if self.table.item(row,1)),default=0)
        extra=max(0,min(code_width,int(width*.3))-sizes[1]);sizes[1]+=extra;sizes[2]-=extra
        for col,size in enumerate(sizes):self.table.setColumnWidth(col,size)
        self.table.horizontalHeaderItem(1).setText('Code')
        self.table.horizontalHeaderItem(1).setToolTip('最终 Code 候选：票面优先；确认无票面 Code 才按分组生成。双击核对来源。')
        self.table.horizontalHeaderItem(3).setText('Qty' if width<800 else 'Quantity')
        self.table.horizontalHeaderItem(4).setText('单价' if width<650 else 'Unit Price')
        self.table.resizeRowsToContents()
    def clear(self):self.scope=None;self.plan={};self.table.setRowCount(0);self.issues=[]
    def key(self):return 'review-item-plan:'+self.scope
    def persist(self,action):
        self.plan.setdefault('history',[]).append(dict(action=action,time=datetime.now(timezone.utc).isoformat()))
        self.review.window.ui_state.put(self.key(),self.plan,self.review.current_company)
    def values(self,source_row):
        return {key:self.review.items.item(source_row,col).text() if self.review.items.item(source_row,col) else '' for col,key in enumerate(self.review.item_keys)}
    def refresh(self):
        r=self.review
        if not r.document or not r.presented:self.clear();return
        scope=r.document['sha256']+':'+r.revision+':'+r.visual_revision
        self.source_rows={str(i):i for i in range(len(r.presented['items'])) if is_item(self.values(i))}
        if scope!=self.scope:
            self.scope=scope;self.plan=r.window.ui_state.get(self.key(),r.current_company,dict(order=list(self.source_rows),groups={},confirmed={}))
        self.row_ids=[key for key in self.plan['order'] if key in self.source_rows]
        old=self.group.currentData();self.group.blockSignals(True);self.group.clear();self.group.addItem('选择原 Stock Group（人工）','')
        for rule in r.window.store.stock_rules(r.current_company):self.group.addItem(rule['name'],rule['name'])
        self.group.setCurrentIndex(max(0,self.group.findData(old)));self.group.blockSignals(False)
        self.rows=[]
        for key in self.row_ids:
            source_row=self.source_rows[key];values=self.values(source_row);field=deepcopy(r.presented['items'][source_row]['values'].get('item_code',{}))
            if values.get('item_code')!=(field.get('value') or ''):field['source']='manual'
            field.setdefault('candidates',[])
            for candidate in field.get('source_candidates',{}).values():
                if candidate.get('value') is not None and candidate['value'] not in field['candidates']:field['candidates'].append(candidate['value'])
            from ..code_quality import fixture_assessment
            local_index=r.presented['items'][source_row].get('local_index')
            quality=fixture_assessment(r.document,r.document['items'][local_index]) if local_index is not None else {}
            self.rows.append(dict(id=key,values=values,code_context=field,code_assessment=quality,code_choice=self.plan.get('code_choices',{}).get(key,{}),group=self.plan['groups'].get(key,''),allocation_key='REVIEW:'+r.document['sha256']+':'+key,confirmation=self.plan['confirmed'].get(key)))
        task=next((t for t in r.window.store.tasks(r.current_company) if t['fingerprint']==r.document['sha256'] and Path(t['source'])==Path(r.document['source_pdf'])),None)
        codes=preview_codes(r.window.store,r.current_company,self.rows,task['id'] if task else None,r.revision)
        self.codes=codes
        self.issues=list(dict.fromkeys([c['error'] for c in codes if c['error']]+([self.plan['error']] if self.plan.get('error') else [])))
        self.updating=True;self.table.setRowCount(len(self.rows));count=0
        try:
            for index,(item,code) in enumerate(zip(self.rows,codes)):
                valid=item['confirmation'] and item['confirmation']['signature']==signature(item['values']) and item['confirmation'].get('code_signature')==code_signature(item);count+=bool(valid)
                badge={'printed':'票面提取','generated':'分组生成','manual':'人工填写','pending':'待核对'}[code['source']]
                code_text=(code['code']+'\n'+badge) if code['code'] else '无法识别 · 待人工核对' if code['error'].startswith('无法识别') else '待核对'
                fields=(str(index+1),code_text,item['values'].get('description',''),item['values'].get('quantity',''),item['values'].get('unit_price',''),item['values'].get('uom',''))
                for col,value in enumerate(fields):
                    cell=QTableWidgetItem(value);cell.setToolTip(value+'\n'+('已人工核对' if valid else '待核对')+' · '+item['group']+' · '+(code['error'] or code['status']))
                    if col<2:cell.setFlags(cell.flags()&~Qt.ItemFlag.ItemIsEditable)
                    self.table.setItem(index,col,cell)
            self.hint.setText(f'SlNo 导出顺序预览 · {count}/{len(self.rows)} 行已核对 · Code 票面优先；预览不占号。')
        finally:self.updating=False
        self.fit()
    def selected(self):
        if self.review.show_item_details.isChecked():
            sources={i.row() for i in self.review.items.selectedItems()}
            return [index for index,key in enumerate(self.row_ids) if self.source_rows[key] in sources]
        return sorted({i.row() for i in self.table.selectedItems()})
    def assign(self):
        group=self.group.currentData()
        if not group or not self.selected():self.review.show_status('请选择商品行及原 Stock Group');return
        for row in self.selected():self.plan['groups'][self.row_ids[row]]=group;self.plan['confirmed'].pop(self.row_ids[row],None)
        self.persist('人工指定 Stock Group');self.refresh()
    def confirm(self,reviewer=None):
        selected=self.selected()
        if not selected:return
        try:
            if self.review.pending:raise ValueError('请先保存人工修正，再核对商品行')
            for row in selected:
                item=self.rows[row]
                if not item['group']:raise ValueError('请先明确指定 Stock Group')
                if self.codes[row]['error']:raise ValueError(self.codes[row]['error'])
                make_item(item['values'],item['group'])
            if not isinstance(reviewer,str):reviewer,ok=QInputDialog.getText(self,'核对商品行','对照原件核对所选商品及 UoM / Unit；请输入核对人：')
            else:ok=True
            if not ok or not reviewer.strip():return
            for row in selected:
                item=self.rows[row];self.plan['confirmed'][item['id']]=dict(reviewer=reviewer.strip(),signature=signature(item['values']),code_signature=code_signature(item),time=datetime.now(timezone.utc).isoformat())
            self.persist('人工核对商品行');self.refresh()
        except ValueError as exc:self.review.show_status(str(exc))
    def choose_code(self):
        from .code_review import CodeReviewDialog
        selected=self.selected()
        if len(selected)!=1:self.review.show_status('请选择一行商品，再核对 Code 来源');return
        row=self.rows[selected[0]];dialog=CodeReviewDialog(row,self)
        if dialog.exec()!=dialog.DialogCode.Accepted:return
        self.apply_code_choice(row['id'],dialog.decision())
    def apply_code_choice(self,key,choice):
        row=next(r for r in self.rows if r['id']==key);resolve(dict(row,code_choice=choice))
        before=deepcopy(self.plan.setdefault('code_choices',{}).get(key))
        self.plan['code_choices'][key]=choice;self.plan['confirmed'].pop(key,None);self.plan['error']=''
        self.plan.setdefault('code_history',[]).append(dict(row=key,before=before,after=deepcopy(choice),reason=choice['reason'],reviewer=choice['reviewer'],time=datetime.now(timezone.utc).isoformat()))
        self.persist('人工核对 Code 来源（原 OCR 保留）');self.refresh()
    def move(self,delta):
        selected=self.selected()
        if len(selected)!=1:return
        index=selected[0];other=index+delta
        if not 0<=other<len(self.row_ids):return
        self.plan['order'][index],self.plan['order'][other]=self.plan['order'][other],self.plan['order'][index]
        self.persist('调整 ERP 商品顺序');self.refresh();self.table.selectRow(other)
    def remove(self):
        selected=self.selected()
        if selected and ModernDialog.confirm(self,'移除导出商品行','仅从 ERP 导出列表移除，原始 OCR、票面数据及历史预约不删除。','确认移除'):
            removed={self.row_ids[i] for i in selected};self.plan['order']=[k for k in self.plan['order'] if k not in removed];self.persist('移除导出行，原件保留');self.refresh()
    def restore(self):self.plan['order']=list(self.source_rows);self.persist('恢复原始候选顺序');self.refresh()
    def edit(self,item):
        if self.updating or item.column()<2:return
        keys={2:'description',3:'quantity',4:'unit_price',5:'uom'};key=keys[item.column()];row=self.source_rows[self.row_ids[item.row()]]
        self.review.items.item(row,self.review.item_keys.index(key)).setText(item.text())
        self.plan['confirmed'].pop(self.row_ids[item.row()],None)
    def locate(self):
        row=self.table.currentRow();col=self.table.currentColumn()
        if row<0 or row>=len(self.row_ids) or col<0:return
        if col==0:self.review.show_evidence(dict(source='authorized_erp_rule',value=str(row+1),evidence=[],notice='SlNo 导出顺序预览'));return
        if col==1:
            item=self.rows[row];code=self.codes[row]
            self.review.show_evidence(dict(item['code_context'],source=code['source'],value=code['code'],notice=code['error'] or code['status'],original_code=item['values'].get('item_code'),stock_group=item['group'],code_choice=item['code_choice'],code_history=[h for h in self.plan.get('code_history',[]) if h['row']==item['id']],retiring_old_reservation=code.get('retiring',False)))
            return
        key={2:'description',3:'quantity',4:'unit_price',5:'uom'}[col];self.review.items.setCurrentCell(self.source_rows[self.row_ids[row]],self.review.item_keys.index(key))
    def preflight(self):
        from ..review_preflight import check
        r=self.review
        if not r.document:self.review.show_status('请先打开一张发票');return
        self.refresh()
        try:
            issues=check(r.window.store,r.current_company,r.window._current_config(),r.document,r.truth.data,self.rows,dirty=r.truth.dirty or bool(r.pending))
        except Exception:
            self.review.show_status('导出前检查无法完成，请检查原件、模板和公司配置；未生成文件');return
        from ..excel import HEADERS
        dialog=QDialog(self);dialog.setWindowTitle('Excel 预览 · 未生成文件');dialog.resize(1050,600)
        layout=QVBoxLayout(dialog);label=QLabel('仅显示候选，未生成文件或预约编号。正式导出功能尚未开放。');label.setWordWrap(True);layout.addWidget(label)
        table=ModernTable(list(HEADERS));table.setRowCount(len(self.rows));layout.addWidget(table,1)
        for i,(row,code) in enumerate(zip(self.rows,self.codes)):
            values=row['values'];shown={0:str(i+1),1:code['code'] if not code['error'] else '',2:values.get('description',''),3:'1',4:values.get('unit_price',''),9:values.get('uom',''),16:values.get('quantity','')}
            for col,value in shown.items():table.setItem(i,col,QTableWidgetItem(str(value or '')))
        details=QPlainTextEdit();details.setReadOnly(True);details.setMaximumHeight(150)
        details.setPlainText('\n'.join((f"第 {x['row']} 行 · " if x.get('row') else '')+x['field']+'：'+x['reason'] for x in issues) if issues else '现有核对检查通过；正式导出仍未开放。')
        layout.addWidget(details);buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Close);buttons.rejected.connect(dialog.reject);layout.addWidget(buttons)
        if issues:
            first=issues[0]
            if first.get('row') and first['row']<=self.table.rowCount():self.table.selectRow(first['row']-1)
            self.review.show_status(f"待核对 {len(issues)} 项；未生成文件。关闭预览后可继续审核。")
        else:self.review.show_status('现有核对检查通过；正式导出仍未开放。')
        dialog.exec()
    def export(self):
        r=self.review
        try:
            if r.process or r.window.thread or r.window.model_center.process:raise ValueError('请等待当前后台任务结束，再导出')
            if r.pending:raise ValueError('请先保存人工修正')
            actual={(s['name'],bool(s['enabled']),s['replacement'],s['start_code']) for s in r.window.store.stock_rules(r.current_company)}
            draft={(s.name,s.enabled,s.replacement,s.start_code) for s in r.window._current_stock_rules()}
            if actual!=draft:raise ValueError('请先保存发票编码规则，再生成 Excel')
            self.refresh()
            if not self.rows or any(not row['confirmation'] or row['confirmation']['signature']!=signature(row['values']) or row['confirmation'].get('code_signature')!=code_signature(row) for row in self.rows):raise ValueError('所保留商品及 Code 来源必须逐行核对；未核实不能导出')
            if not ModernDialog.confirm(self,'导出 Dry Run Excel','仅导出已核对商品及 Code 来源，票面 Code 优先；仅确认缺码的商品使用模拟序列。旧预约改用票面 Code 后保留并停用，不复用。重复导出更新本票分析 Excel，不上传 ERP。发票整体仍需核实。','确认模拟导出'):return
            config=r.window._current_config();company=r.current_company;source=r.document['source_pdf'];sha=r.document['sha256'];revision=r.revision;rows=self.rows;simulated=bool(r.document.get('simulated'))
            def action(_):
                try:return export_review(r.window.store,company,config,source,sha,revision,rows,simulated=simulated)
                except (ValueError,OSError) as exc:
                    r.window.store.log(company,'商品导出待核对：'+str(exc),'WARNING','ITEM_IMPORT_REVIEW',dict(sha=sha));return dict(needs_review=str(exc))
            def done(result):
                self.plan['error']=result.get('needs_review','');self.persist('导出暂停待核对' if self.plan['error'] else '已导出 Dry Run Excel')
                r.show_status('待核对：'+self.plan['error'] if self.plan['error'] else 'Dry Run Excel 已生成并重新校验：'+result['path']);self.refresh();r.window.refresh()
            r.window._start_job(action,done)
        except ValueError as exc:
            if self.scope:self.plan['error']=str(exc);self.persist('导出前检查待核对');self.refresh()
            r.show_status('待核对：'+str(exc))

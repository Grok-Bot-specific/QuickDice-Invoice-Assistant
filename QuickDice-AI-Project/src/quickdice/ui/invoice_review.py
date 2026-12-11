"""Local OCR review workstation. Heavy work runs in a cancellable child process."""
import json
import hashlib
from pathlib import Path
import sys
import uuid
from PySide6.QtCore import QProcess, QProcessEnvironment, QTimer, Qt, QRectF, QSize, Signal, QRect,QEvent
from PySide6.QtGui import QColor, QPen, QPixmap, QPainter
from PySide6.QtWidgets import (QFileDialog,
    QGraphicsScene,
    QGraphicsView,
    QTabWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
    QRubberBand,
    QStackedWidget,
    QTabBar)
from .components import ModernTable
from ..ocr.repository import ReviewRepository
from ..scanner import PROJECT_ROOT, validate_output

FIELD_LABELS={'supplier_invoice_no':'Supplier Invoice No', 'invoice_date':'Invoice Date',
 'supplier_name':'Supplier Name','supplier_vat_number':'Supplier VAT Number','supplier_address':'Supplier Address',
 'currency':'Currency','amount_before_tax':'Amount Before Tax','vat_amount':'VAT Amount','invoice_total':'Invoice Total'}
FIELD_LABELS.update(buyer_name='Buyer / Customer Name',buyer_vat_number='Buyer VAT Number',
    document_number='Document Number',purchase_order_number='Purchase Order No',amount_before_discount='Amount Before Discount',
    discount_amount='Total Discount',rounding_adjustment='Round Off',balance_due='Balance Due')


class AdaptiveTabs(QTabWidget):
    """Inactive date forms must not force the OCR workstation to their minimum height."""
    def __init__(self):
        super().__init__()
        self.currentChanged.connect(lambda _:self.updateGeometry())

    def minimumSizeHint(self):
        widget=self.currentWidget()
        return QSize(200,(widget.minimumSizeHint().height() if widget else 100)+self.tabBar().sizeHint().height()+8)


class PdfEvidenceView(QGraphicsView):
    regionSelected=Signal(object)
    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setMinimumSize(180,150)
        self.setBackgroundBrush(QColor('#EDF0F5'))
        self.image_size=(1,1)
        self.boxes=[]
        self.selection_mode=False;self.anchor=None;self.auto_fit=True
        self.band=QRubberBand(QRubberBand.Shape.Rectangle,self.viewport())

    def load(self,path):
        self.scene().clear()
        self.boxes=[]
        pixmap=QPixmap(str(path))
        self.image_size=(pixmap.width(),pixmap.height())
        self.scene().addPixmap(pixmap)
        self.scene().setSceneRect(QRectF(pixmap.rect()))
        self.fit()

    def fit(self):
        self.auto_fit=True
        if not self.scene().sceneRect().isEmpty():
            self.fitInView(self.scene().sceneRect(),Qt.AspectRatioMode.KeepAspectRatio)

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if getattr(self,'auto_fit',False):self.fit()

    def zoom(self,factor):
        self.auto_fit=False;self.scale(factor,factor)

    def set_selection_mode(self,enabled):
        self.selection_mode=enabled
        self.setDragMode(QGraphicsView.DragMode.NoDrag if enabled else QGraphicsView.DragMode.ScrollHandDrag)
        self.viewport().setCursor(Qt.CursorShape.CrossCursor if enabled else Qt.CursorShape.OpenHandCursor)

    def mousePressEvent(self,event):
        if self.selection_mode and event.button()==Qt.MouseButton.LeftButton:
            self.anchor=event.position().toPoint();self.band.setGeometry(QRect(self.anchor,QSize()));self.band.show();return
        super().mousePressEvent(event)

    def mouseMoveEvent(self,event):
        if self.anchor is not None:self.band.setGeometry(QRect(self.anchor,event.position().toPoint()).normalized());return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self,event):
        if self.anchor is not None:
            start=self.mapToScene(self.anchor);end=self.mapToScene(event.position().toPoint());self.anchor=None;self.band.hide()
            rect=QRectF(start,end).normalized().intersected(self.sceneRect());w,h=self.image_size
            if w>0 and h>0 and rect.width()>8 and rect.height()>8:self.regionSelected.emit([rect.left()/w,rect.top()/h,rect.right()/w,rect.bottom()/h])
            return
        super().mouseReleaseEvent(event)

    def zoom_box(self,box):
        w,h=self.image_size;x0,y0,x1,y1=box
        self.auto_fit=False;self.fitInView(QRectF(x0*w,y0*h,(x1-x0)*w,(y1-y0)*h),Qt.AspectRatioMode.KeepAspectRatio)

    def highlight(self,evidence):
        for item in self.boxes: self.scene().removeItem(item)
        self.boxes=[]
        w,h=self.image_size
        for token in evidence:
            x0,y0,x1,y1=token['box']
            self.boxes.append(self.scene().addRect(x0*w,y0*h,(x1-x0)*w,(y1-y0)*h,QPen(QColor('#6554B5'),3)))
        if self.boxes: self.ensureVisible(self.boxes[0])


class CurrentStack(QStackedWidget):
    def minimumSizeHint(self):
        return self.currentWidget().minimumSizeHint() if self.currentWidget() else QSize(120,80)


class SectionTabs(QTabBar):
    currentIndexChanged=Signal(int)
    def __init__(self):
        super().__init__();self.setExpanding(True);self.currentChanged.connect(self.currentIndexChanged.emit)
    def addItem(self,title):self.addTab(title)


class ReviewSections(QWidget):
    def __init__(self):
        super().__init__();layout=QVBoxLayout(self);layout.setContentsMargins(0,0,0,0)
        self.selector=SectionTabs();self.selector.setAccessibleName('日常审核：基本信息、商品、待核对问题')
        self.stack=CurrentStack();layout.addWidget(self.selector);layout.addWidget(self.stack,1)
        self.selector.currentIndexChanged.connect(self.stack.setCurrentIndex)
        self.stack.currentChanged.connect(lambda *_:self.stack.updateGeometry())
    def addTab(self,widget,title):self.stack.addWidget(widget);self.selector.addItem(title)


class ReadableFields(ModernTable):
    def __init__(self):
        super().__init__(['字段','结构化提议值','人工修正值','来源 / 状态'],editable=True)
        self.setWordWrap(True);self.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.horizontalHeader().setMinimumSectionSize(45)
        self.horizontalHeader().setStretchLastSection(False)
    def resizeEvent(self,event):
        super().resizeEvent(event)
        width=max(200,self.viewport().width())
        for col,ratio in enumerate((.25,.30,.27,.18)):self.setColumnWidth(col,int(width*ratio))
        self.resizeRowsToContents()


class InvoiceReview(QWidget):
    def __init__(self,window):
        super().__init__()
        self.window=window
        self.process=None
        self.process_kind='ocr'
        self.cancel_path=None
        self.document=None
        self.result_path=None
        self.repository=None
        self.page_index=0
        self.stdout_buffer=''
        self.stderr_buffer=''
        self._populating=False
        self.pending={}
        self.current_company=None
        self.result_files=[]
        self.setMinimumWidth(0)
        from .workbench_layout import build_workbench
        build_workbench(self)

    def company_changed(self):
        if self.process: return
        self.current_company=self.window.company_id
        self.document=None;self.pending.clear();self.fields.setRowCount(0);self.items.setRowCount(0)
        if hasattr(self,'item_import'):self.item_import.clear()
        self.view.scene().clear();self.results.clear();self.result_files=[]
        self.diagnostics.clear();self.raw.clear();self.audit.clear()
        self.pdf_path.clear();self.result_path=None;self.repository=None
        self.truth.data=None;self.truth.dirty=False;self.truth.table.setRowCount(0);self.full_value.clear()
        self.vision_panel.clear();self.differences.clear();self.workbench_differences.clear();self.business_differences.clear();self.evidence_details.clear();self.ai_settings.load()
        self.presented=None;self.audit_originals={};self.problem_summary.setText('请选择当前公司的发票。')
        if hasattr(self.window,'model_center'):self.window.model_center.company_changed()
        repo=ReviewRepository(self.window.store.path.parent/'ocr-settings.sqlite3')
        settings=repo.settings(self.current_company) if self.current_company else {}
        self.provider.blockSignals(True);self.fallback.blockSignals(True);self.filename_rule.blockSignals(True)
        self.provider.setCurrentIndex(max(0,self.provider.findData(settings.get('provider','rapid-en'))))
        self.fallback.setCurrentIndex(max(0,self.fallback.findData(settings.get('fallback',''))))
        self.filename_rule.setText(settings.get('filename_rule',''))
        self.warning_threshold.setText(settings.get('warning_threshold','0.00'))
        if settings.get('splitter_sizes'):self.splitter.setSizes(settings['splitter_sizes'])
        self.provider.blockSignals(False);self.fallback.blockSignals(False);self.filename_rule.blockSignals(False)

    def save_settings(self,*_):
        if self.window.company_id is None:return
        from ..ocr.finance import number
        threshold=number(self.warning_threshold.text())
        if threshold is None or not threshold.is_finite() or threshold<0:
            self.show_status('差异提示阈值必须为非负金额；原设置未变更');return
        repo=ReviewRepository(self.window.store.path.parent/'ocr-settings.sqlite3')
        settings=repo.settings(self.window.company_id)
        settings.update(provider=self.provider.currentData(),fallback=self.fallback.currentData(),filename_rule=self.filename_rule.text(),splitter_sizes=self.splitter.sizes(),warning_threshold=str(threshold))
        repo.save_settings(self.window.company_id,settings)

    def choose_pdf(self):
        path,_=QFileDialog.getOpenFileName(self,'选择真实采购发票',str(PROJECT_ROOT/'Sample-Invoices'),'PDF (*.pdf)')
        if path:self.pdf_path.setText(path)

    def run(self,batch=False,region=None):
        if self.process:return
        if self.has_unsaved:
            self.show_status('请先保存或放弃当前人工修改 / 标准答案标注，再开始新任务。');return
        try:
            company=self.window._require_company()
            config=self.window._current_config()
            pdf=Path(self.pdf_path.text()).resolve(strict=True) if not batch else None
            root=Path(config.invoice_root).resolve(strict=True) if config.invoice_root else (pdf.parent if pdf else None)
            if root is None:raise ValueError('请先配置原始发票根目录')
            if pdf:pdf.relative_to(root)
            if not config.output_root:raise ValueError('请先在文件夹页配置分析结果目录')
            output=validate_output(Path(config.output_root),root,Path(config.reference_root) if config.reference_root else None)
            args=['-m','quickdice.ocr.worker','--root',str(root),'--output',str(output),'--company',str(company),'--provider',self.provider.currentData()]
            if pdf:args+=['--pdf',str(pdf)]
            if self.filename_rule.text():args+=['--filename-rule',self.filename_rule.text()]
            if self.fallback.currentData():args+=['--fallback',self.fallback.currentData()]
            temp=PROJECT_ROOT/'.work-tmp';temp.mkdir(exist_ok=True)
            self.cancel_path=temp/('ocr-cancel-'+uuid.uuid4().hex)
            args+=['--cancel-file',str(self.cancel_path)]
            if region:args+=['--page',str(self.page_index+1),'--region',*[str(x) for x in region]]
            self.save_settings()
            process=QProcess(self)
            env=QProcessEnvironment.systemEnvironment()
            env.insert('PYTHONPATH',str(PROJECT_ROOT/'src'));env.insert('PYTHONUTF8','1');env.insert('PYTHONIOENCODING','utf-8')
            env.insert('OMP_THREAD_LIMIT','2');env.insert('TEMP',str(temp));env.insert('TMP',str(temp))
            process.setProcessEnvironment(env)
            python=Path(sys.executable).with_name('python.exe')
            process.setProgram(str(python));process.setArguments(args);process.setWorkingDirectory(str(PROJECT_ROOT))
            process.readyReadStandardOutput.connect(self.read_stdout)
            process.readyReadStandardError.connect(self.read_stderr)
            process.finished.connect(self.finished)
            process.errorOccurred.connect(self.process_error)
            self.process=process;self.process_kind='ocr';self.current_company=company;self.stdout_buffer='';self.stderr_buffer=''
            self.window.store.log(company,'开始本地真实 OCR（全部待核实）','INFO','OCR_LOCAL',{'provider':self.provider.currentData(),'batch':batch,'erp_write':False})
            self.set_busy(True);self.progress.setRange(0,0)
            self.show_status('本地 OCR 处理中，可取消；不会操作真实 ERP。')
            process.start()
        except Exception as exc:self.show_status(str(exc))

    def set_busy(self,busy):
        for control in [self.start,self.batch,self.provider,self.fallback,self.filename_rule,self.pdf_path,self.region_button]:control.setEnabled(not busy)
        self.cancel.setEnabled(busy)
        self.window.company_box.setEnabled(not busy)
        self.window.company_save.setEnabled(not busy)

    def process_error(self,error):
        self.show_status('OCR 子进程错误：'+self.process.errorString())
        if error==QProcess.ProcessError.FailedToStart:
            self.process.deleteLater();self.process=None;self.set_busy(False)
            self.progress.setRange(0,1);self.progress.setValue(0)

    def stop(self):
        if not self.process:return
        self.cancel_path.touch()
        self.show_status('正在取消：已发送视觉请求仍可能计费，预算占用将保留。' if self.process_kind=='vision' else '正在取消：等待当前 OCR 调用返回，完整页面缓存会保留。')
        target=self.process
        QTimer.singleShot(5000,lambda:target.kill() if self.process is target and target.state()!=QProcess.ProcessState.NotRunning else None)

    def read_stderr(self):
        self.stderr_buffer=(self.stderr_buffer+bytes(self.process.readAllStandardError()).decode('utf-8','replace'))[-12000:]

    def read_stdout(self):
        self.stdout_buffer+=bytes(self.process.readAllStandardOutput()).decode('utf-8','replace')
        while '\n' in self.stdout_buffer:
            line,self.stdout_buffer=self.stdout_buffer.split('\n',1)
            try:event=json.loads(line)
            except json.JSONDecodeError:continue
            kind=event.get('event')
            if kind in ('page','page_start'):
                self.progress.setRange(0,event['total'])
                self.progress.setValue(event['page'] if kind=='page' else event['page']-1)
                self.show_status(f"{Path(event['pdf']).name} · 第 {event['page']}/{event['total']} 页"+(' · 缓存' if event['cached'] else ''))
            elif kind=='result':
                path=event['path']
                self.result_files.append(path);self.results.addItem(Path(json.loads(Path(path).read_text('utf-8'))['source_pdf']).name,path)
                self.results.setCurrentIndex(self.results.count()-1)
                self.results.setVisible(self.results.count()>1)
            elif kind=='region':
                self.raw.setPlainText('局部 OCR（补充证据，尚未替换结构化值）\n'+Path(event['path']).read_text('utf-8'))
                self.open_section('raw')
            elif kind=='vision_result':
                self.load_vision(Path(event['path']))
                self.show_status('视觉结果来自本地缓存，无新增 API 调用' if event.get('cached') else '真实视觉模型结果已保存，全部待核实。')
            elif kind=='vision_fallback':
                self.review_sections.selector.setCurrentIndex(0);self.show_status(event['message'])
            elif kind=='quality_retry':
                self.progress.setRange(0,0)
                self.show_status(f"正在本地重读 {event['field']} · 第 {event['page']} 页；原始值保留")
            elif kind in ('error','cancelled'):self.show_status(event.get('message','识别失败'))
            elif kind=='done':self.show_status(f"本地处理结束：{event.get('succeeded',0)} 张待核实，{event.get('failed',0)} 张失败；未执行 Phase 2B。")

    def finished(self,exit_code,exit_status):
        self.read_stdout();self.read_stderr()
        cancelled=bool(self.cancel_path and self.cancel_path.exists())
        if exit_code and not cancelled and self.stderr_buffer.strip():self.show_status('OCR 失败：'+self.stderr_buffer[-1500:])
        if cancelled:self.show_status('已取消视觉实验；已发送请求可能计费，未知费用保留占用。请检查台账后再决定是否重新授权。' if self.process_kind=='vision' else '已取消。重新执行时复用完整页面缓存；未完成页面会重试。')
        label='视觉实验' if self.process_kind=='vision' else '本地 OCR'
        self.window.store.log(self.current_company,label+('已取消' if cancelled else '进程结束'),'INFO' if not exit_code else 'ERROR','VISION_AI' if self.process_kind=='vision' else 'OCR_LOCAL',{'exit_code':exit_code,'cancelled':cancelled,'erp_write':False})
        self.process.deleteLater();self.process=None;self.set_busy(False)
        self.ai_settings.refresh()
        self.progress.setRange(0,1);self.progress.setValue(0 if exit_code or cancelled else 1)

    def show_status(self,message):
        self.status.setText(message)

    def select_result(self,index):
        path=self.results.itemData(index)
        if path:self.load_result(Path(path))

    def open_result(self):
        path,_=QFileDialog.getOpenFileName(self,'打开识别结果',str(PROJECT_ROOT/'outputs'),'Invoice JSON (invoice*.json)')
        if path:self.load_result(Path(path))

    def load_result(self,path):
        assigned=False
        try:
            if self.has_unsaved:
                self.show_status('存在未保存的人工修正，请先保存或放弃修改。')
                return
            company=self.window._require_company()
            data=json.loads(Path(path).read_text('utf-8'))
            if data['company_id']!=str(company):raise ValueError('该识别结果属于其他公司，禁止混用')
            from ..relocation import relocated
            original_pdf=data['source_pdf'];pdf=relocated(original_pdf,expected_sha=data['sha256'])
            if not data.get('simulated') and (not pdf.is_file() or hashlib.sha256(pdf.read_bytes()).hexdigest()!=data['sha256']):
                raise ValueError('原 PDF 不存在或哈希不一致，不能加载历史结果')
            if str(pdf)!=original_pdf:
                data['historical_source_pdf']=original_pdf;data['source_pdf']=str(pdf)
                for page in data.get('pages',[]):
                    if page.get('image'):page['image']=str(relocated(page['image']))
            from ..ocr.extraction import evidence_projection
            data=evidence_projection(data)
            repository=next((p/'review.sqlite3' for p in Path(path).parents if (p/'review.sqlite3').is_file()),None)
            if repository is None:raise ValueError('未找到识别结果的修正数据库')
            self.document=data;self.current_company=company;self.result_path=Path(path);self.pending={}
            assigned=True
            self.locating_truth=False;self.region_button.setChecked(False)
            # Locate audit store up the mirrored hierarchy, bounded by output path.
            self.repository=ReviewRepository(repository)
            corrections=self.repository.corrections(company,data['sha256'])
            self.revision=hashlib.sha256(json.dumps([data['fields'],data['items']],sort_keys=True,ensure_ascii=False).encode()).hexdigest()
            from ..ocr.provenance import correction_overlay
            latest,unmapped=correction_overlay(corrections,data,self.revision)
            self._populating=True
            self.field_keys=list(data['fields'])
            self.fields.setRowCount(len(self.field_keys))
            for row,key in enumerate(self.field_keys):
                field=data['fields'][key]
                source={'structured':'结构化','rule':'规则计算','local_reference':'本地补充','ocr':'OCR','manual':'人工'}.get(field['source'],field['source'])
                state='候选冲突 / 待核实' if field.get('status')=='candidate_conflict' else '待核实'
                for col,value in enumerate([FIELD_LABELS.get(key,key),field['value'] or '',latest.get(key,''),('manual / 人工' if key in latest else source)+'\n'+state]):
                    item=QTableWidgetItem(value)
                    if col!=2:item.setFlags(item.flags()&~Qt.ItemFlag.ItemIsEditable)
                    item.setToolTip(json.dumps(field,ensure_ascii=False,indent=2))
                    self.fields.setItem(row,col,item)
            self.item_keys=['description','quantity','unit_price','uom','unit','line_amount','vat','item_code','discount','discounted_unit_price','vat_rate','gross_amount']
            self.items.setRowCount(len(data['items']))
            for row,line in enumerate(data['items']):
                for col,key in enumerate(self.item_keys):
                    field=line.get(key,{'value':None,'evidence':[]});value=latest.get(f'items.{row}.{key}',field['value'] or '')
                    item=QTableWidgetItem(value);item.setToolTip(json.dumps(field,ensure_ascii=False,indent=2));self.items.setItem(row,col,item)
            self._populating=False
            self.fields.resizeRowsToContents();self.items.resizeRowsToContents()
            self.truth.load(data,path)
            self.fields.clearSelection();self.fields.setCurrentCell(-1,-1)
            self.items.clearSelection();self.items.setCurrentCell(-1,-1)
            self.full_value.clear()
            self.setup.setChecked(False)
            self.pdf_path.setText(data['source_pdf']);self.page_index=0;self.display_page()
            from ..ocr.finance import diagnostic_snapshot
            checks=diagnostic_snapshot(data,self.warning_threshold.text())
            self.diagnostics.set_checks(checks,data['issues'],data['filename_candidates'])
            self.ai_settings.show_advice(data)
            self.vision_panel.clear();self.differences.clear();self.workbench_differences.clear();self.business_differences.clear();self.evidence_details.clear()
            from ..vision.service import cache_key
            stored=self.ai_settings.ledger.cache(company,cache_key(data,self.ai_settings.ledger.settings(company)))
            if stored and stored.exists():self.load_vision(stored,select=False)
            for record in self.ai_settings.ledger.results(company,data['sha256']):
                if Path(record['path']).is_file():self.load_vision(Path(record['path']),select=False)
            self.audit.setPlainText('重新识别后待人工关联的商品修正（原记录完整保留）：\n'+json.dumps(unmapped,ensure_ascii=False,indent=2)+'\n\n全部修正：\n'+json.dumps(corrections,ensure_ascii=False,indent=2))
            self.refresh_projection()
            self.show_status(f"{Path(data['source_pdf']).name} · 真实识别 · {len(data['pages'])} 页 / {len(data['items'])} 个商品候选 · 待核实")
        except Exception as exc:
            self._populating=False
            if assigned:
                # Never bind a new PDF/hash to rows left over from the previous document.
                self.document=None;self.presented=None;self.result_path=None;self.repository=None
                self.fields.setRowCount(0);self.items.setRowCount(0);self.item_import.clear()
                self.view.scene().clear();self.view.boxes=[];self.view.image_size=(1,1);self.view.scene().setSceneRect(QRectF())
                self.truth.data=None;self.truth.dirty=False;self.truth.table.setRowCount(0)
            self.vision_panel.clear();self.differences.clear();self.workbench_differences.clear();self.business_differences.clear();self.diagnostics.clear();self.raw.clear();self.full_value.clear();self.evidence_details.clear();self.audit.clear();self.pdf_path.clear()
            self.show_status(str(exc))

    def display_page(self):
        if not self.document:return
        page=self.document['pages'][self.page_index]
        self.view.load(page['image'])
        self.page_label.setText(f"{self.page_index+1} / {len(self.document['pages'])}")
        self.raw.setPlainText(page['kind']+'\n'+json.dumps(page['quality'],ensure_ascii=False)+'\n\n'+'\n'.join(f"[{t['provider']}] {t['text']}" for t in page['tokens']+page['embedded']))

    def change_page(self,delta):
        if self.document:self.page_index=max(0,min(len(self.document['pages'])-1,self.page_index+delta));self.display_page()

    def show_evidence(self,field):
        evidence=field['evidence']
        self.view.highlight([])
        if evidence:
            self.page_index=evidence[0]['page']-1;self.display_page()
            self.view.highlight([t for t in evidence if t['page']==self.page_index+1])
        self.evidence_details.setPlainText(json.dumps(field,ensure_ascii=False,indent=2)+'\n\n'+'\n'.join(self.document['issues']))
        visual=field.get('source')=='vision_ai_candidate'
        text=('AI 声称的票面摘录（未核实）：' if visual else '字段 OCR 摘录（未确认）：')+field.get('cell_ocr_original',' | '.join(t['text'] for t in evidence))
        text+=('\n视觉 AI 候选：' if visual else '\n结构化候选：')+str(field.get('value'))
        text+='\nPDF 原件核实：'+str(field.get('pdf_verified') or '尚未逐项确认')
        text+='\n人工修正：'+str(field.get('manual_value') or '尚未修正')+'\n来源 / 状态：'+field.get('source','证据')+' / 待核实'
        if 'calculation_reference' in field:text+='\n只读计算参考：'+str(field['calculation_reference'])+' / 差异：'+str(field.get('difference'))
        if field.get('rechecks'):text+='\n局部重识别候选已保留，请在证据工作区查看。'
        if 'original_code' in field:
            labels={'printed':'票面提取','generated':'分组生成','manual':'人工填写','pending':'待核对'}
            text+='\n票面 Code（保留值）：'+str(field['original_code'] or '未读到；不代表不存在')+'\n最终 Code 候选：'+str(field.get('value') or '留空 / 待核对')+' · '+labels.get(field.get('source'),'待核对')
            text+='\n原 Stock Group：'+str(field.get('stock_group') or '未选择')+'\nCode 状态：'+field.get('notice','待核对')
            text+='\n来源位置：'+'；'.join(f"第 {t['page']} 页 {t['box']}" for t in evidence)
            for record in field.get('code_history',[]):text+=f"\nCode 人工决定：{record.get('before')} → {record.get('after')}；理由 {record['reason']}；核对人 {record['reviewer']}；时间 {record['time']}"
            if field.get('retiring_old_reservation'):text+='\n已有旧 GSCode：改用经核对票面/人工 Code 后停用，历史保留且不复用。'
        self.full_value.setPlainText(text)

    def highlight_field(self):
        row=self.fields.currentRow()
        if self.document and 0<=row<len(self.field_keys):
            field=dict(self.presented['fields'][self.field_keys[row]] if self.presented else self.document['fields'][self.field_keys[row]]);field['manual_value']=self.fields.item(row,2).text()
            from ..ocr.provenance import confirmation_valid
            verified=self.truth.data.get('fields',{}).get(self.field_keys[row],{}) if self.truth.data else {}
            if confirmation_valid(verified,self.document):field['pdf_verified']=verified
            self.show_evidence(field)

    def highlight_item(self):
        row,col=self.items.currentRow(),self.items.currentColumn()
        if self.document and row>=0 and col>=0:
            line=self.presented['items'][row] if self.presented else None
            field=dict(line['values'].get(self.item_keys[col],{'value':None,'evidence':[]}) if line else self.document['items'][row].get(self.item_keys[col],{'value':None,'evidence':[]}))
            field['cell_ocr_original']=' | '.join(t.get('raw_text') or t['text'] for t in field['evidence'])
            field['manual_value']=self.items.item(row,col).text()
            self.show_evidence(field)

    def edit_field(self,item):
        if not self._populating and self.document and item.column()==2:
            self.pending[self.field_keys[item.row()]]=item.text();self.correction_footer.setVisible(not self.detail_toggle.isChecked())

    def edit_item(self,item):
        if not self._populating and self.document:
            self.pending[self.item_audit_key(item.row(),self.item_keys[item.column()])]=item.text();self.correction_footer.setVisible(not self.detail_toggle.isChecked())

    def save_corrections(self):
        if not self.document or not self.repository:return
        if not self.pending:self.show_status('没有待保存的人工修正');return
        if not self.reason.text().strip():self.show_status('请填写人工修正依据');return
        try:
            from ..ocr.provenance import correction_overlay
            previous,_=correction_overlay(self.repository.corrections(self.current_company,self.document['sha256']),self.document,self.revision)
            for key,value in self.pending.items():
                if key in self.audit_originals:original=self.audit_originals[key]
                elif key.startswith('items.'):
                    _,row,field=key.split('.');original=self.document['items'][int(row)].get(field,{'value':None,'evidence':[]})
                else:original=self.document['fields'][key]
                self.repository.correct(self.current_company,self.document['sha256'],key,original,previous.get(key,original['value']),value,self.reason.text(),self.revision)
            self.pending.clear()
            self.load_result(self.result_path)
            self.show_status('人工修正已单独记录；OCR 原始证据与结构化原值已保留。')
        except Exception as exc:self.show_status(str(exc))

    def discard_corrections(self):
        self.pending.clear()
        if self.result_path:self.load_result(self.result_path)

    def run_region(self):
        try:
            box=[float(x.strip()) for x in self.region_box.text().split(',')]
            if len(box)!=4:raise ValueError('需要4个归一化坐标')
            self.run(region=box)
        except ValueError as exc:self.show_status(str(exc))

    @property
    def has_unsaved(self):return bool(self.pending) or self.truth.dirty

    def selected_region(self,box):
        self.region_button.setChecked(False)
        if not self.document:self.show_status('请先打开识别结果');return
        if getattr(self,'cloud_select_only',False):
            self.cloud_select_only=False;self.region_box.setText(','.join(str(x) for x in box));self.view.highlight([{'box':box}]);self.show_status('云端候选区域已记录，尚未发送；请到模型设置确认范围并授权。');return
        if self.locating_truth:
            self.locating_truth=False;self.truth.bind_region(self.page_index+1,box)
            self.view.highlight([{'box':box}]);return
        self.pdf_path.setText(self.document['source_pdf'])
        self.view.highlight([{'box':box}])
        self.run(region=box)

    def locate_truth(self):
        self.open_section('truth')
        self.locating_truth=True;self.region_button.setChecked(True)
        self.show_status('请在左侧 PDF 框选所选标准字段的实际来源位置；本次框选只关联证据。')

    def focus_table(self):
        if not self.document:return
        table=next((t for t in self.document.get('tables',[]) if t['page']==self.page_index+1),None)
        if table:self.view.zoom_box(table['bbox'])
        else:self.show_status('当前页没有可靠的表格区域，请使用框选或放大按钮。')

    def run_vision(self):
        if self.process:return
        if not self.document:self.show_status('请先打开当前公司的真实 PDF 识别结果');return
        if self.has_unsaved:self.show_status('请先保存或放弃人工修正与标准答案标注');return
        try:
            from ..vision.service import manifest
            from .components import ModernDialog
            company=str(self.window._require_company());settings=self.ai_settings
            active=self.window.model_center.store.default(company)
            saved=settings.ledger.settings(company)
            if not active or active['model']!=saved.model or active['profile']!=(saved.profile or saved.provider):
                raise ValueError('请先在配置 Agent 验证平台，并测试、应用默认视觉模型；真实传输仍需单独授权，不会发送发票。')
            config=settings.ledger.settings(company).validate(for_call=True)
            if settings.read().public()!=config.public():raise ValueError('请先保存 AI 设置')
            if Path(self.pdf_path.text()).resolve()!=Path(self.document['source_pdf']).resolve():raise ValueError('所选路径与当前审核 PDF 不一致，请先打开对应的识别结果')
            info=manifest(self.document,company)
            from ..vision.transfer import validate
            scope=validate(settings.scope(),info['pages']);selected=scope['pages']
            actor=settings.actor.text().strip()
            if not actor:raise ValueError('请填写传输授权人姓名')
            message=f"文件：{Path(info['pdf']).name}\nSHA-256：{info['sha256']}\n仅页面：{selected}；区域：{scope['regions'] or '所选页整页'}\n接收方：{config.provider} / {config.model}\n输入类型：{scope['input_type']}；OCR 辅助文字 {'是（仅授权范围）' if config.include_ocr else '否'}\n批次预算上限 USD {config.batch_budget_usd}；单票 HTTP 次数上限 {config.max_calls}。\n已核对所选平台的数据处理条款，仍可能有服务端保留。费用未知时保留预算占用。\n只授权此范围，不授权其他页、发票或平台。"
            if not ModernDialog.confirm(self,'确认本次财务页面传输',message,'授权本文件并调用'):return
            if settings.batch_id is None:raise ValueError('请先明确新建实验批次；不会自动重置预算')
            grant=settings.ledger.grant(company,info['sha256'],config,selected,actor,scope=scope)
            temp=PROJECT_ROOT/'.work-tmp';temp.mkdir(exist_ok=True);self.cancel_path=temp/('vision-cancel-'+uuid.uuid4().hex)
            args=['-m','quickdice.vision.worker','--document',str(self.result_path),'--ledger',str(settings.ledger.path),
                '--workspace',str(self.window.store.path.parent.resolve()),'--output',str(self.window.store.path.parent/'vision-results'),
                '--company',company,'--batch',settings.batch_id,'--grant',grant,'--cancel',str(self.cancel_path),'--scope',json.dumps(scope)]
            process=QProcess(self);env=QProcessEnvironment.systemEnvironment()
            env.insert('PYTHONPATH',str(PROJECT_ROOT/'src'));env.insert('PYTHONUTF8','1');env.insert('PYTHONIOENCODING','utf-8')
            env.insert('TEMP',str(temp));env.insert('TMP',str(temp));process.setProcessEnvironment(env)
            process.setProgram(str(Path(sys.executable).with_name('python.exe')));process.setArguments(args);process.setWorkingDirectory(str(PROJECT_ROOT))
            process.readyReadStandardOutput.connect(self.read_stdout);process.readyReadStandardError.connect(self.read_stderr)
            process.finished.connect(self.finished);process.errorOccurred.connect(self.process_error)
            self.process=process;self.process_kind='vision';self.stdout_buffer='';self.stderr_buffer='';self.current_company=company
            self.set_busy(True);self.progress.setRange(0,0);self.show_status('视觉实验后台处理中；可以取消，已发送请求仍可能计费。');process.start()
        except ValueError as exc:self.show_status(str(exc))
        except Exception:self.show_status('视觉实验未启动，请检查配置与 Windows 安全凭据；没有明文备用方式。')

    def load_vision(self,path,select=True):
        data=json.loads(Path(path).read_text('utf-8'))
        if data.get('simulated') or not self.document or (data.get('company_id'),data.get('sha256'))!=(str(self.current_company),self.document['sha256']):raise ValueError('视觉结果公司/PDF不一致或为模拟结果')
        self.vision_panel.load(data)
        if not self.truth.dirty:
            self.differences.load(self.document,data,self.truth.data);self.workbench_differences.load(self.document,data,self.truth.data);self.business_differences.load(self.document,data,self.truth.data)
        self.refresh_projection()
        if select:self.open_section('basic')

    def refresh_vision_comparison(self,index):
        if not self.document or not self.vision_panel.data:return
        if self.truth.dirty:
            self.differences.clear();self.workbench_differences.clear();self.business_differences.clear();self.differences.status.setText('存在未保存的标准答案确认，请先保存，再计算对照指标。');return
        self.differences.load(self.document,self.vision_panel.data,self.truth.data);self.workbench_differences.load(self.document,self.vision_panel.data,self.truth.data);self.business_differences.load(self.document,self.vision_panel.data,self.truth.data)

    def open_section(self,name):
        from .navigation import Page
        if name=='ai':self.window.nav.setCurrentRow(Page.AI);return
        self.window.nav.setCurrentRow(Page.INVOICES)
        if name in ('basic','items','problems'):
            self.detail_toggle.setChecked(False);self.review_sections.selector.setCurrentIndex(('basic','items','problems').index(name));return
        mapping={'evidence':0,'raw':1,'audit':2,'truth':3,'vision':4}
        self.detail_toggle.setChecked(True);self.detail_tabs.setCurrentIndex(mapping[name])

    def toggle_item_columns(self,expanded):
        for col in range(13):self.items.setColumnHidden(col,not expanded and col not in (0,1,2,5,6))
        widths={0:235,1:75,2:105,5:110,6:95}
        for col,width in widths.items():self.items.setColumnWidth(col,width)
        if not expanded:self.fit_item_columns()

    def eventFilter(self,watched,event):
        if hasattr(self,'items') and watched is self.items.viewport() and event.type()==QEvent.Type.Resize:
            QTimer.singleShot(0,self.fit_item_columns)
        return super().eventFilter(watched,event)

    def fit_item_columns(self):
        if self.show_item_details.isChecked():return
        width=max(300,self.items.viewport().width()-2)
        for col,full,short in ((0,'Description','描述'),(1,'Quantity','数量'),(2,'Unit Price','单价'),(5,'Line Amount','行金额'),(6,'VAT','VAT')):
            header=self.items.horizontalHeaderItem(col)
            header.setText(short if width<650 else full);header.setToolTip(full)
        for col,ratio in ((0,.43),(1,.10),(2,.16),(5,.17),(6,.14)):self.items.setColumnWidth(col,int(width*ratio))
        self.items.resizeRowsToContents()

    def item_audit_key(self,row,key):
        line=self.presented['items'][row] if self.presented else {'local_index':row}
        if line['local_index'] is not None:return f"items.{line['local_index']}.{key}"
        return f"vision:{self.visual_revision}:items:{line['visual_index']}:{key}"

    def refresh_projection(self):
        if not self.document:return
        from .presentation import project
        from ..ocr.schema import BASIC_FIELDS
        # Cloud candidates stay in comparison only. No automatic adoption into OCR/ERP rows.
        self.presented=project(self.document,None)
        self.cloud_revision=hashlib.sha256(json.dumps([self.vision_panel.data['fields'],self.vision_panel.data['items']],sort_keys=True).encode()).hexdigest() if self.vision_panel.data else ''
        self.visual_revision=''  # independent cloud results cannot reset or replace the OCR review plan
        corrections=self.repository.corrections(self.current_company,self.document['sha256']) if self.repository else []
        from ..ocr.provenance import correction_overlay
        latest,_=correction_overlay(corrections,self.document,self.revision)
        for record in corrections:
            if record['field'].startswith('vision:'+self.visual_revision+':'):latest[record['field']]=record['after_value']
        latest.update(self.pending);self.audit_originals={};self._populating=True
        try:
            self.field_keys=list(self.document['fields']) if self.show_all_fields.isChecked() else [k for k in BASIC_FIELDS if k in self.document['fields']]
            self.fields.setRowCount(len(self.field_keys))
            for row,key in enumerate(self.field_keys):
                field=self.presented['fields'][key];self.audit_originals[key]=field
                for col,value in enumerate((FIELD_LABELS.get(key,key),field['value'] or '',latest.get(key,''),('人工修正 · ' if key in latest else '')+field['presentation_status'])):
                    cell=QTableWidgetItem(value);cell.setToolTip(json.dumps(field,ensure_ascii=False,indent=2))
                    if col!=2:cell.setFlags(cell.flags()&~Qt.ItemFlag.ItemIsEditable)
                    self.fields.setItem(row,col,cell)
            self.items.setRowCount(len(self.presented['items']))
            for row,line in enumerate(self.presented['items']):
                for col,key in enumerate(self.item_keys):
                    field=line['values'].get(key,{'value':None,'evidence':[]});audit=self.item_audit_key(row,key);self.audit_originals[audit]=field
                    value=latest.get(audit,field['value'] or '')
                    cell=QTableWidgetItem(value);cell.setToolTip(json.dumps(field,ensure_ascii=False,indent=2))
                    if line['unmatched'] or field.get('presentation_conflict'):cell.setForeground(QColor('#B54708'))
                    self.items.setItem(row,col,cell)
            self.fields.resizeRowsToContents();self.items.resizeRowsToContents()
            self.fields.clearSelection();self.items.clearSelection();self.fields.setCurrentCell(-1,-1);self.items.setCurrentCell(-1,-1)
        finally:self._populating=False
        issues=self.problem_rows()
        self.problem_summary.setText('\n'.join(issues[:3])+ (f'\n另有 {len(issues)-3} 项，请查看字段状态或诊断列表。' if len(issues)>3 else '') if issues else '暂无额外差异提示；全部候选仍需对照原件核实。')
        self.problem_summary.setToolTip('\n'.join(issues))
        self.correction_footer.setVisible(bool(self.pending) and not self.detail_toggle.isChecked() and self.review_sections.selector.currentIndex()<2)
        self.full_value.clear()
        if hasattr(self,'item_import'):self.item_import.refresh()

    def problem_rows(self):
        if not self.document:return []
        rows=[]
        if self.presented:
            from ..ocr.schema import BASIC_FIELDS
            for key,field in self.presented['fields'].items():
                if field.get('presentation_conflict'):rows.append(FIELD_LABELS.get(key,key)+'：不同识别候选，请对照原图')
                elif key in BASIC_FIELDS and field.get('value') is None:rows.append(FIELD_LABELS.get(key,key)+'：未可靠识别，需要核对')
            if self.presented['unmatched_visual_rows']:rows.append('有补充商品候选未建立行对应；不能按行号直接合并')
        for check in self.document.get('checks',[]):
            if check.get('status')=='suspicious':rows.append(check['label']+'：存在差异，仅作提示，票面值未调整')
        if hasattr(self,'item_import'):rows.extend('商品编码 / 导出：'+issue for issue in self.item_import.issues)
        return rows[:20]

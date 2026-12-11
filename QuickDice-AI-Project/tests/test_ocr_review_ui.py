"""Real Qt widget tests with explicitly synthetic, isolated unit data."""
from hashlib import sha256
import json
from PIL import Image
import pytest
from PySide6.QtWidgets import QApplication, QAbstractItemView
from quickdice.ocr.schema import Invoice, PageResult, Value, Token, ITEM_FIELDS
from quickdice.ocr.pipeline import atomic_json
from quickdice.ocr.repository import ReviewRepository
from quickdice.storage import Store
from quickdice.ui.window import MainWindow
from quickdice.ui.navigation import Page


@pytest.fixture
def review_case(tmp_path):
    app=QApplication.instance() or QApplication([])
    win=MainWindow(Store(tmp_path/'app.sqlite3'))
    win.company_box.setEditText('SYNTHETIC UNIT COMPANY A');win._activate_company()
    image=tmp_path/'synthetic.png';Image.new('RGB',(200,300),'white').save(image)
    evidence=Token('UNIT-123',[.1,.1,.3,.2],.8,'synthetic',1)
    invoice=Invoice('synthetic-unit.pdf','unit-sha',str(win.company_id),[PageResult(1,'Scanned PDF',200,300,str(image))],simulated=True)
    invoice.fields={'supplier_invoice_no':Value('UNIT-123',evidence=[evidence])}
    invoice.items=[{key:Value('synthetic description' if key=='description' else None,evidence=[evidence]) for key in ITEM_FIELDS}]
    result=tmp_path/'analysis'/'invoice.json';atomic_json(result,invoice.to_dict())
    repo=ReviewRepository(tmp_path/'review.sqlite3')
    win.nav.setCurrentRow(Page.INVOICES);win.show();app.processEvents()
    win.invoice_review.load_result(result);app.processEvents()
    yield app,win,win.invoice_review,result,repo
    win.close();app.processEvents()


def test_review_preserves_seven_pages_and_editable_correction_column(review_case):
    _,win,review,_,_=review_case
    assert win.pages.count()==4 and review.review_sections.selector.count()==3
    assert review.fields.editTriggers()!=QAbstractItemView.EditTrigger.NoEditTriggers
    assert review.fields.item(0,1).text()=='UNIT-123'


def test_excel_preview_is_read_only_and_marks_unconfirmed(review_case):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QDialog,QTableWidget,QPlainTextEdit
    app,win,review,_,_=review_case
    before=review.result_path.read_bytes();observed={}
    def inspect_and_close():
        dialog=app.activeModalWidget();assert isinstance(dialog,QDialog)
        table=dialog.findChild(QTableWidget);details=dialog.findChild(QPlainTextEdit)
        observed['columns']=table.columnCount();observed['issues']=details.toPlainText();dialog.reject()
    QTimer.singleShot(0,inspect_and_close)
    review.item_import.preflight()
    assert observed['columns']==17 and observed['issues']
    assert review.result_path.read_bytes()==before


def test_evidence_selection_maps_original_page(review_case):
    app,_,review,_,_=review_case
    review.fields.selectRow(0);app.processEvents()
    assert review.page_index==0 and len(review.view.boxes)==1
    assert review.view.boxes[0].rect().x()==20


def test_manual_correction_audit_never_overwrites_raw_result(review_case):
    _,_,review,result,repo=review_case
    before=sha256(result.read_bytes()).hexdigest()
    review.fields.item(0,2).setText('UNIT-124');review.reason.setText('Synthetic unit fixture check')
    review.save_corrections()
    rows=repo.corrections('1','unit-sha')
    assert rows[0]['after_value']=='UNIT-124' and json.loads(rows[0]['original_json'])['value']=='UNIT-123'
    assert sha256(result.read_bytes()).hexdigest()==before
    assert review.fields.item(0,2).text()=='UNIT-124'
    assert review.fields.item(0,3).text().startswith('人工修正')


def test_missing_correction_reason_blocks_save(review_case):
    _,_,review,_,repo=review_case
    review.fields.item(0,2).setText('UNIT-124');review.save_corrections()
    assert repo.corrections('1','unit-sha')==[]


def test_item_correction_retains_original_evidence(review_case):
    _,_,review,_,repo=review_case
    review.items.item(0,1).setText('2');review.reason.setText('Synthetic quantity check');review.save_corrections()
    record=repo.corrections('1','unit-sha')[0]
    assert record['field']=='items.0.quantity'
    assert json.loads(record['original_json'])['evidence'][0]['text']=='UNIT-123'


def test_new_extraction_revision_does_not_reapply_old_line_edits(review_case):
    _,_,review,result,_=review_case
    review.items.item(0,1).setText('2');review.reason.setText('Synthetic old revision');review.save_corrections()
    data=json.loads(result.read_text('utf-8'));data['items'][0]['description']['value']='changed extraction'
    atomic_json(result,data);review.load_result(result)
    assert review.items.item(0,1).text()==''
    assert '2' in review.audit.toPlainText() and '待人工关联' in review.audit.toPlainText()


def test_header_manual_value_is_retained_after_new_ocr_revision(review_case):
    _,_,review,result,repo=review_case
    review.fields.item(0,2).setText('MANUALLY VERIFIED');review.reason.setText('Synthetic PDF check');review.save_corrections()
    data=json.loads(result.read_text('utf-8'));data['fields']['supplier_invoice_no']['value']='NEW OCR CANDIDATE'
    atomic_json(result,data);review.load_result(result)
    assert review.fields.item(0,2).text()=='MANUALLY VERIFIED'
    assert review.fields.item(0,1).text()=='NEW OCR CANDIDATE'
    assert repo.corrections('1','unit-sha')[0]['before_value']=='UNIT-123'


def test_source_region_binding_does_not_start_ocr_or_confirm_value(review_case):
    _,_,review,_,_=review_case
    review.truth.table.selectRow(0);review.truth.request_location()
    assert review.locating_truth
    review.selected_region([.1,.2,.3,.4])
    cell=review.truth.data['fields']['supplier_invoice_no']
    assert review.process is None and not review.locating_truth
    assert cell['bbox']==[.1,.2,.3,.4] and cell['page']==1 and not cell['confirmed']
    review.truth.dirty=False


def test_company_diagnostic_threshold_is_saved_independently(review_case):
    _,win,review,_,_=review_case
    review.warning_threshold.setText('0.01');review.save_settings()
    settings=ReviewRepository(win.store.path.parent/'ocr-settings.sqlite3')
    assert settings.settings(win.company_id)['warning_threshold']=='0.01'
    assert settings.settings('OTHER')=={}


def test_switching_documents_clears_previous_field_evidence(review_case):
    _,_,review,result,_=review_case
    review.fields.selectRow(0)
    assert 'UNIT-123' in review.full_value.toPlainText()
    data=json.loads(result.read_text('utf-8'));data['sha256']='second-document'
    data['fields']['supplier_invoice_no']['value']='SECOND DOCUMENT'
    other=result.with_name('invoice-second.json');atomic_json(other,data)
    review.load_result(other)
    assert review.document['sha256']=='second-document'
    assert review.full_value.toPlainText()=='' and review.view.boxes==[]


def test_ai_settings_default_off_and_key_excluded_from_config(review_case):
    _,_,review,_,_=review_case
    settings=review.ai_settings
    settings.key.setText('SYNTHETIC-SECRET-NEVER-IN-CONFIG')
    assert not settings.cloud.isChecked() and not settings.pages.isChecked() and not settings.ack.isChecked()
    assert 'SYNTHETIC-SECRET-NEVER-IN-CONFIG' not in json.dumps(settings.read().public())
    assert settings.key.echoMode()==__import__('PySide6.QtWidgets',fromlist=['QLineEdit']).QLineEdit.EchoMode.Password
    review.run_vision()
    assert review.process is None and '授权' in review.status.text()
    assert settings.ledger.calls('1')==[]


def test_financial_diagnostics_table_hides_json_and_keeps_fields_separate(review_case):
    app,_,review,_,_=review_case
    review.review_sections.selector.setCurrentIndex(2);app.processEvents()
    assert review.diagnostics.table.columnCount()==5 and not review.diagnostics.details.isVisible()
    before=review.diagnostics.toPlainText()
    review.fields.selectRow(0)
    assert review.diagnostics.toPlainText()==before and 'UNIT-123' in review.evidence_details.toPlainText()


def test_standard_answer_row_confirmation_requires_explicit_checkbox_and_name(review_case):
    from PySide6.QtCore import Qt
    _,_,review,result,_=review_case;truth=review.truth
    truth.mode.setCurrentIndex(3)
    assert truth.table.rowCount()==1 and not truth.data['items'][0]['description']['confirmed']
    last=truth.table.columnCount()-1
    truth.table.item(0,last).setCheckState(Qt.CheckState.Checked)
    messages=[];truth.feedback.connect(messages.append);truth.save()
    assert '姓名' in messages[-1] and not truth.path.exists()
    truth.reviewer.setText('SYNTHETIC ROW REVIEWER');truth.save()
    saved=json.loads(truth.path.read_text('utf-8'))
    assert saved['items'][0]['description']['confirmed'] and saved['items'][0]['description']['human_confirmed_value']=='synthetic description'
    assert json.loads(result.read_text('utf-8'))['items'][0]['description']['value']=='synthetic description'


def test_opening_row_mode_does_not_revoke_partial_field_confirmation(review_case):
    _,_,review,_,_=review_case;truth=review.truth
    truth.data['items'][0]['description'].update(confirmed=True,reviewer='SYNTHETIC partial')
    truth.mode.setCurrentIndex(3);truth.collect()
    assert truth.data['items'][0]['description']['confirmed']


def test_field_without_evidence_clears_previous_highlight(review_case):
    _,_,review,_,_=review_case
    review.fields.selectRow(0);assert review.view.boxes
    review.show_evidence({'value':'UNLOCATED','source':'vision_ai_candidate','evidence':[]})
    assert not review.view.boxes and 'AI 声称' in review.full_value.toPlainText()


def test_financial_row_selection_keeps_reference_readonly_and_highlights_source(review_case):
    _,_,review,_,_=review_case
    before=json.loads(json.dumps(review.document))
    source=review.document['fields']['supplier_invoice_no']['evidence']
    review.diagnostics.set_checks([dict(label='SYNTHETIC VAT',code='unit.vat',observed='1.00',calculated='1.01',difference='-0.01',status='suspicious',evidence=source)])
    review.diagnostics.table.selectRow(0)
    assert review.document==before and '只读计算参考：1.01' in review.full_value.toPlainText()
    assert review.view.boxes


def test_six_page_migration_has_physical_independent_model_center(review_case):
    app,win,review,_,_=review_case
    from quickdice.ui.navigation import TITLES
    assert tuple(b.text() for b in win.nav.buttons)==TITLES
    assert win.pages.count()==4 and review.review_sections.selector.count()==3
    assert not win.model_center.isAncestorOf(review.ai_settings)   # 高级/对照评估已移除
    # 规则模板已并入配置页（编码进抽屉）；模型中心的平台与测试已并排显示
    assert win.rules_tabs.count()==3 and win.model_center.tabs.count()>=1
    for i in range(4):win.nav.setCurrentRow(i);app.processEvents();assert win.pages.currentIndex()==i


def test_daily_review_details_are_opt_in_and_edits_reveal_save_bar(review_case):
    app,_,review,_,_=review_case
    # 主工作台已从导航移除，评审面板不再随页面显示；这里只校验状态
    assert not review.pending and not review.detail_toggle.isChecked()
    assert not review.raw.isVisible()
    review.fields.item(0,2).setText('SYNTHETIC MANUAL')
    assert not review.correction_footer.isHidden() and review.pending
    review.discard_corrections();review.open_section('audit');app.processEvents()
    assert review.detail_toggle.isChecked() and not review.audit.isHidden()
    review.open_section('basic');assert not review.detail_toggle.isChecked()


def test_unified_visual_conflict_keeps_raw_local_result(review_case):
    from copy import deepcopy
    _,_,review,_,_=review_case
    before=deepcopy(review.document)
    visual=deepcopy(review.document);visual['simulated']=True;visual['fields']['supplier_invoice_no']['value']='SYNTHETIC AI DIFFERENT'
    visual['fields']['supplier_invoice_no']['source']='vision_ai_candidate';visual['items']=[]
    review.vision_panel.data=visual;review.refresh_projection()
    assert review.fields.item(0,1).text()=='UNIT-123' and review.vision_panel.data['fields']['supplier_invoice_no']['value']=='SYNTHETIC AI DIFFERENT'
    assert review.visual_revision==''  # cloud candidates do not replace or re-scope local review
    assert review.document==before and not review.pending
    review.fields.selectRow(0);assert 'SYNTHETIC AI DIFFERENT' not in review.evidence_details.toPlainText()
    assert review.vision_panel.data['fields']['supplier_invoice_no']['value']=='SYNTHETIC AI DIFFERENT'


def test_model_tests_declined_consent_start_no_process(review_case,monkeypatch):
    from quickdice.ui.components import ModernDialog
    _,_,review,_,_=review_case;center=review.window.model_center
    monkeypatch.setattr(review.ai_settings.vault,'get',lambda *_:'SYNTHETIC_KEY')
    prompts=[];monkeypatch.setattr(ModernDialog,'confirm',lambda *args:prompts.append(args) or False)
    center.start('discover')
    assert prompts and center.process is None and not center.store.records('1')


def test_platform_and_manual_models_persist_and_switch_company_cleanly(review_case):
    app,win,review,_,_=review_case;center=win.model_center
    center.label.setText('SYNTHETIC PLATFORM A');center.kind.setCurrentIndex(center.kind.findData('manual'));center.add_profile()
    profile=center.selected();center.manual.setText('synthetic-manual');center.manual_model()
    assert center.store.models('1',profile)[0]['id']=='synthetic-manual'
    center.key.setText('UNSAVED_SYNTHETIC_KEY');win.company_box.setEditText('SYNTHETIC COMPANY B');win._activate_company();app.processEvents()
    assert center.key.text()=='' and not center.store.models(str(win.company_id),profile)
    win.company_box.setEditText('SYNTHETIC UNIT COMPANY A');win._activate_company();app.processEvents()
    assert center.profiles.findData(profile)>=0 and center.store.models('1',profile)


def test_old_company_ai_config_survives_model_center_relayout(review_case):
    _,win,review,_,_=review_case
    settings=review.ai_settings
    settings.calls.setValue(5);settings.budget.setText('2.50');settings.save()
    settings.load()
    assert settings.calls.value()==5 and settings.budget.text()=='2.50'
    assert settings.ledger.settings(win.company_id).cloud_enabled is False


def test_compact_workbench_keeps_daily_controls_inside_viewport(review_case):
    app,win,review,_,_=review_case
    win.resize(1090,560);win.nav.setCurrentRow(Page.INVOICES);review.review_sections.selector.setCurrentIndex(1);app.processEvents()
    for control in (review.region_button,review.detail_toggle,review.start):
        point=control.mapTo(win,control.rect().bottomRight())
        assert 0<=point.y()<win.height()-win.statusBar().height()
    assert win.page_widgets[Page.INVOICES].height()<=win.pages.widget(Page.INVOICES).viewport().height()+1
    win.nav.setCurrentRow(5);app.processEvents()
    assert win.business_issues.columnWidth(0)>=180
    assert win.business_issues.columnWidth(1)>win.business_issues.columnWidth(2)


def test_cross_company_result_rejected_and_old_data_cleared(review_case):
    app,win,review,result,_=review_case
    win.company_box.setEditText('SYNTHETIC UNIT COMPANY B');win._activate_company();app.processEvents()
    assert review.document is None and review.fields.rowCount()==0
    review.load_result(result)
    assert review.document is None and '其他公司' in review.status.text()


@pytest.mark.parametrize('size',[(1090,560),(900,470),(1280,670),(1520,810)])
def test_review_parent_width_does_not_overflow(review_case,size):
    app,win,review,_,_=review_case
    win.resize(*size);app.processEvents()
    assert win.page_widgets[Page.INVOICES].width()<=win.pages.widget(Page.INVOICES).viewport().width()+1
    assert review.fields.horizontalScrollBar() is not None

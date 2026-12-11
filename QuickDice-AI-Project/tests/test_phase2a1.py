"""Synthetic unit cases; actual recognition metrics use independently confirmed materials."""
import json
from dataclasses import asdict
from pathlib import Path
import pytest
from PySide6.QtCore import Qt,QPoint
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest
from PIL import Image
from quickdice.ocr.schema import Invoice,Value,Token,PageResult,BASIC_FIELDS,ITEM_FIELDS
from quickdice.ocr.finance import validate
from quickdice.ocr.tables import _split_token,_numbers
from quickdice.ocr.ground_truth import candidate_workspace,evaluate_scopes,save_workspace
from quickdice.ui.invoice_review import PdfEvidenceView
from quickdice.ui.ground_truth_panel import GroundTruthPanel


def value(text):return Value(text,evidence=[Token(str(text),[.1,.2,.2,.22],.9,'SYNTHETIC',1)])


def invoice():
    doc=Invoice('synthetic-unit.pdf','synthetic-sha','UNIT',[PageResult(1,'Scanned PDF',200,300,'')],simulated=True)
    doc.fields={key:value(None) for key in BASIC_FIELDS}
    doc.fields.update(amount_before_tax=value('90.00'),vat_amount=value('13.50'),invoice_total=value('103.50'),currency=value('SAR'),amount_before_discount=value('100.00'),discount_amount=value('10.00'))
    item={key:value(None) for key in ITEM_FIELDS}
    item.update(description=value('Synthetic service'),quantity=value('1'),unit_price=value('100'),discount=value('10'),line_amount=value('90'),vat_rate=value('15'),vat=value('13.50'),gross_amount=value('103.50'))
    doc.items=[item];return doc


def test_decimal_discount_and_tax_checks_do_not_rewrite_values():
    doc=invoice();doc.fields['invoice_total']=value('103.51')
    original=doc.fields['invoice_total'].value;checks=validate(doc)
    assert doc.fields['invoice_total'].value==original
    assert next(c for c in checks if c['code']=='invoice.discount')['status']=='consistent'
    assert next(c for c in checks if c['code']=='line.0.vat')['calculated']=='13.50'


def test_failed_arithmetic_and_missing_tax_stay_reviewable():
    doc=invoice();doc.fields['invoice_total']=value('999.00');validate(doc)
    assert any(c['code']=='invoice.total' and c['status']=='suspicious' for c in doc.checks)
    doc.fields['vat_amount']=value(None);validate(doc)
    assert next(c for c in doc.checks if c['code']=='invoice.total')['status']=='unresolved'


def test_currency_precision_is_flagged_without_rounding():
    doc=invoice();doc.fields['invoice_total']=value('103.5001');validate(doc)
    assert any(c['code']=='precision.invoice_total' for c in doc.checks)
    assert doc.fields['invoice_total'].value=='103.5001'


def test_numeric_cell_splits_preserve_raw_text_and_geometry():
    tokens=_split_token(Token('130.00 0.00',[.1,.2,.5,.22],.95,'SYNTHETIC',1),[.1,.3,.5])
    assert [t.text for t in tokens]==['130.00','0.00']
    assert all(t.raw_text=='130.00 0.00' and 'approximate' in t.operation for t in tokens)
    assert _numbers('.92.00')==['92.00']
    assert _numbers('.92')==[]  # A potentially valid leading fractional dot is not stripped.


def test_partial_confirmation_does_not_claim_full_accuracy():
    predicted=invoice().to_dict();truth=candidate_workspace(predicted)
    for key in ('supplier_invoice_no','invoice_total'):
        truth['fields'][key].update(confirmed=True,reviewer='Synthetic reviewer',confirmed_at='2026-10-26T00:00:00+03:00',confirmation_source='human_annotation_ui',page_confirmed=True,source_sha256=predicted['sha256'])
    truth['row_count'].update(confirmed=True,reviewer='Synthetic reviewer')
    result=evaluate_scopes(predicted,truth)
    assert result['fields']['invoice_total']['assessed']
    assert not result['fields']['supplier_name']['assessed']
    assert result['line_detection_recall'] is None and result['invoice_usability']=='needs_review'


def test_equal_row_count_does_not_prove_recall_and_duplicate_rows_not_double_counted():
    predicted=invoice().to_dict();truth=candidate_workspace(predicted)
    truth['row_count'].update(confirmed=True,reviewer='Synthetic reviewer')
    row=truth['items'][0]['__row__'];row.update(confirmed=True,reviewer='Synthetic reviewer',confirmed_at='2026-10-26T00:00:00+03:00',confirmation_source='human_annotation_ui',page_confirmed=True,source_sha256=predicted['sha256'])
    assert evaluate_scopes(predicted,truth)['line_detection_recall']==1
    truth['items'].append(json.loads(json.dumps(truth['items'][0])))
    truth['row_count']['value']=2
    assert evaluate_scopes(predicted,truth)['line_detection_recall']==.5


def test_standard_answers_are_versioned_and_not_implicitly_confirmed(tmp_path):
    data=candidate_workspace(invoice().to_dict());path=tmp_path/'ground-truth.json'
    assert not data['confirmed'] and not data['items_confirmed']
    save_workspace(path,data);data['fields']['invoice_total']['value']='manual'
    save_workspace(path,data)
    prior=next((tmp_path/'history').rglob('*.json'))
    assert json.loads(prior.read_text('utf-8'))['fields']['invoice_total']['value']=='103.50'


def test_pdf_mouse_box_emits_normalized_region(tmp_path):
    app=QApplication.instance() or QApplication([])
    path=tmp_path/'synthetic.png';Image.new('RGB',(300,400),'white').save(path)
    view=PdfEvidenceView();view.resize(400,500);view.show();view.load(path);app.processEvents()
    regions=[];view.regionSelected.connect(regions.append);view.set_selection_mode(True)
    QTest.mousePress(view.viewport(),Qt.MouseButton.LeftButton,pos=QPoint(50,50))
    QTest.mouseMove(view.viewport(),QPoint(180,220))
    QTest.mouseRelease(view.viewport(),Qt.MouseButton.LeftButton,pos=QPoint(180,220))
    assert regions and 0<=regions[0][0]<regions[0][2]<=1
    view.close()


def test_annotation_edit_invalidates_confirmation_and_requires_reviewer(tmp_path):
    app=QApplication.instance() or QApplication([])
    doc=invoice().to_dict();panel=GroundTruthPanel();panel.load(doc,tmp_path/'invoice.json')
    panel.table.item(0,1).setText('changed')
    assert panel.dirty and panel.table.item(0,4).checkState()==Qt.CheckState.Unchecked
    panel.table.item(0,3).setText('1');panel.table.item(0,4).setCheckState(Qt.CheckState.Checked)
    messages=[];panel.feedback.connect(messages.append);panel.save()
    assert messages and '姓名' in messages[-1]
    panel.close()




def test_confirmed_checkpoints_are_not_loaded_by_recognition():
    from quickdice.scanner import PROJECT_ROOT
    for name in ('extraction.py','tables.py','finance.py','parties.py','pipeline.py','providers.py'):
        source=(PROJECT_ROOT/'src/quickdice/ocr'/name).read_text('utf-8')
        assert 'confirmed-checkpoints' not in source and '171864.11' not in source and 'RN2026-001667' not in source


def test_legacy_base_group_restoration_preserves_disabled_rule_and_numbering(store,company):
    with store.connection() as db:
        db.execute('INSERT INTO stock_rule_archive VALUES (?,?,?,?,?,?,?)',(company,'Goods',0,'Material','UNIT0001',7,'synthetic-fixture'))
        db.execute('DELETE FROM stock_rules WHERE company_id=? AND name=?',(company,'Goods'))
    store.company('TEST COMPANY')
    assert not any(r['name']=='Goods' for r in store.stock_rules(company))
    rule=store.archived_stock_rule(company,'Goods')
    assert not rule['enabled'] and rule['replacement']=='Material' and rule['start_code']=='UNIT0001' and rule['next_offset']==7


def test_background_job_result_is_delivered_on_gui_thread(store):
    import time
    from PySide6.QtCore import QThread
    from quickdice.ui.window import MainWindow
    app=QApplication.instance() or QApplication([])
    window=MainWindow(store);received=[]
    window._start_job(lambda progress:42,lambda result:received.append((result,QThread.currentThread()==app.thread())))
    deadline=time.monotonic()+10
    while window.thread is not None and time.monotonic()<deadline:
        app.processEvents();QTest.qWait(20)
    assert window.thread is None and received==[(42,True)]
    window.close();app.processEvents()

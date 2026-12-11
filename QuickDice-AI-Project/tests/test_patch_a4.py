"""a4 controlled fixtures only: no real keys, cloud requests or ERP operations."""
from copy import deepcopy
from pathlib import Path
from hashlib import sha256
import json
import pytest
from openpyxl import load_workbook
from quickdice.domain import StockRule
from quickdice.review_export import export_review,preview_codes,signature,is_item,decimal_value
from quickdice.code_resolution import code_signature
from quickdice.vision.model_catalog import CatalogStore,run_experiment,synthetic_body
from quickdice.ocr.tables import _role
from test_ocr_review_ui import review_case


@pytest.fixture
def export_case(store,company,tmp_path):
    config=store.config(company);root=tmp_path/'input';root.mkdir();source=root/'deep'/'COST CENTER'/'synthetic.pdf';source.parent.mkdir(parents=True);source.write_bytes(b'EXPLICIT SYNTHETIC FIXTURE - NOT A REAL INVOICE')
    config.invoice_root=str(root);config.output_root=str(tmp_path/'out');store.save_config(company,config)
    rules=[StockRule(r['name']) for r in store.stock_rules(company)]
    rules[0]=StockRule('Goods',False,'Material','MTRL-07894');store.save_stock_rules(company,rules)
    digest=sha256(source.read_bytes()).hexdigest()
    rows=[]
    for index in range(2):
        values=dict(description=f'SYNTHETIC ITEM {index}',quantity='2',unit_price='12.3456',uom='EA',unit='1',item_code='')
        row=dict(values=values,group='Goods',allocation_key='REVIEW:'+digest+':'+str(index),code_choice=dict(mode='absent',reviewer='SYNTHETIC REVIEWER',reason='Synthetic fixture explicitly has no printed code'))
        row['confirmation']=dict(signature=signature(values),code_signature=code_signature(row),reviewer='SYNTHETIC REVIEWER');rows.append(row)
    return store,company,config,source,digest,rows


def test_review_export_keeps_source_and_seventeen_columns(export_case):
    store,company,config,source,digest,rows=export_case;before=deepcopy(rows)
    result=export_review(store,company,config,source,digest,'REV-UNIT',rows)
    assert rows==before and sha256(source.read_bytes()).hexdigest()==digest
    book=load_workbook(result['path']);sheet=book.active
    assert sheet.max_column==17 and sheet.max_row==3
    assert [sheet.cell(r,1).value for r in (2,3)]==[1,2]
    assert [sheet.cell(r,2).value for r in (2,3)]==['MTRL-07894','MTRL-07895']
    assert sheet['C2'].value=='SYNTHETIC ITEM 0' and sheet['D2'].value==1 and sheet['E2'].value==12.3456
    assert sheet['J2'].value=='EA' and sheet['Q2'].value==2
    for row in sheet.iter_rows(min_row=2):assert all(c.value is None for i,c in enumerate(row,1) if i not in {1,2,3,4,5,10,17})
    book.close()


def test_reorder_remove_retry_keeps_codes_and_regenerates_slno(export_case):
    store,company,config,source,digest,rows=export_case
    export_review(store,company,config,source,digest,'REV-UNIT',rows)
    result=export_review(store,company,config,source,digest,'REV-UNIT',rows[::-1])
    book=load_workbook(result['path']);assert book.active['A2'].value==1 and book.active['B2'].value=='MTRL-07895' and book.active['C2'].value=='SYNTHETIC ITEM 1';book.close()
    result=export_review(store,company,config,source,digest,'REV-UNIT',rows[1:])
    book=load_workbook(result['path']);assert book.active.max_row==2 and book.active['A2'].value==1;book.close()
    assert next(r for r in store.stock_rules(company) if r['name']=='Goods')['next_offset']==2


def test_preview_and_missing_confirmation_consume_no_numbers(export_case):
    store,company,config,source,digest,rows=export_case
    for _ in range(3):assert preview_codes(store,company,rows)[0]['code']=='MTRL-07894'
    rows[0]['confirmation']=None
    with pytest.raises(ValueError,match='未核对'):export_review(store,company,config,source,digest,'REV-UNIT',rows)
    assert store.stock_rules(company)[0]['next_offset']==0


def test_changed_recognition_binding_pauses_without_new_number(export_case):
    store,company,config,source,digest,rows=export_case;export_review(store,company,config,source,digest,'REV-UNIT',rows)
    with pytest.raises(ValueError,match='识别版本'):export_review(store,company,config,source,digest,'NEW-REV',rows)
    assert store.stock_rules(company)[0]['next_offset']==2


def test_conflicting_later_row_prevents_earlier_new_reservation(export_case):
    store,company,config,source,digest,rows=export_case
    export_review(store,company,config,source,digest,'REV-UNIT',rows[1:])
    task=store.tasks(company)[0]
    preview=preview_codes(store,company,rows,task['id'],'NEW-REV')
    assert preview[1]['status']=='待核对'
    with pytest.raises(ValueError,match='识别版本'):export_review(store,company,config,source,digest,'NEW-REV',rows)
    assert store.stock_rules(company)[0]['next_offset']==1


def test_enabled_group_keeps_code_empty_even_when_pdf_has_item_code(export_case):
    store,company,config,source,digest,rows=export_case
    for row in rows:
        row['group']='Material';row['values']['item_code']='SYNTHETIC-PRINTED-'+row['allocation_key'][-1];row['code_choice']={}
        row['confirmation'].update(signature=signature(row['values']),code_signature=code_signature(row))
    result=export_review(store,company,config,source,digest,'REV-UNIT',rows)
    book=load_workbook(result['path']);assert book.active['B2'].value=='SYNTHETIC-PRINTED-0';book.close()
    assert store.stock_rules(company)[0]['next_offset']==0


def test_duplicate_sequence_detected_before_any_allocation(export_case):
    store,company,config,source,digest,rows=export_case
    rules=[StockRule(r['name'],bool(r['enabled']),r['replacement'],r['start_code']) for r in store.stock_rules(company)]
    rules[1]=StockRule('Services',False,'Material','MTRL-07894')
    with pytest.raises(ValueError,match='冲突'):store.save_stock_rules(company,rules)
    # Simulate pre-existing legacy invalid configuration, then verify export also guards it.
    with store.connection() as db:db.execute("UPDATE stock_rules SET enabled=0,replacement='Material',start_code='MTRL-07894' WHERE company_id=? AND name='Services'",(company,))
    rows[1]['group']='Services';rows[1]['confirmation']['code_signature']=code_signature(rows[1])
    with pytest.raises(ValueError,match='重复'):export_review(store,company,config,source,digest,'REV-UNIT',rows)
    assert all(r['next_offset']==0 for r in store.stock_rules(company))


def test_company_separation_and_wrong_source_root_rejected(export_case):
    store,company,config,source,digest,rows=export_case;other=store.company('SYNTHETIC OTHER COMPANY');other_config=store.config(other)
    other_config.invoice_root=str(source.parent/'other');Path(other_config.invoice_root).mkdir();other_config.output_root=config.output_root
    with pytest.raises(ValueError,match='扫描根'):export_review(store,other,other_config,source,digest,'REV-UNIT',rows)
    assert all(r['next_offset']==0 for r in store.stock_rules(company))


@pytest.mark.parametrize('description',['SlNo','Description','Total 123.00','VAT: 15.00','Notes: not an item','المجموع'])
def test_summary_header_and_notes_never_enter_export(description):assert not is_item(dict(description=description))


@pytest.mark.parametrize('header',['Product Code','Item Code','رمز الصنف'])
def test_printed_code_header_is_distinct_from_excel_serial(header):
    assert _role(header)=='item_code' and _role('SlNo')=='serial_no'


def test_ambiguous_decimal_not_guessed_and_fractional_values_preserved():
    assert str(decimal_value('1,234.5678'))=='1234.5678'
    with pytest.raises(ValueError):decimal_value('1,50')
    with pytest.raises(ValueError):decimal_value(None)


def test_item_import_ui_separates_rule_values_and_raw_fields(review_case):
    app,win,r,result,_=review_case
    assert r.item_import.table.columnCount()==6 and r.item_import.table.item(0,0).text()=='1'
    assert r.item_import.table.item(0,1).text()=='待核对'
    assert r.items.horizontalHeaderItem(7).text()=='票面 Item Code'
    before=deepcopy(r.document)
    for key,text in [('quantity','2'),('unit_price','10.00'),('uom','EA'),('unit','1')]:r.items.item(0,r.item_keys.index(key)).setText(text)
    r.reason.setText('SYNTHETIC manual values');r.save_corrections()
    panel=r.item_import;panel.table.selectRow(0);panel.group.setCurrentIndex(panel.group.findData('Goods'));panel.assign();panel.table.selectRow(0);panel.confirm('SYNTHETIC REVIEWER')
    assert not panel.plan['confirmed']  # missing OCR code is not proof of absence
    panel.apply_code_choice(panel.row_ids[0],dict(mode='manual',value='SYNTHETIC-PRINTED',reviewer='SYNTHETIC REVIEWER',reason='Controlled manual Code fixture'));panel.table.selectRow(0);panel.confirm('SYNTHETIC REVIEWER')
    assert len(panel.plan['confirmed'])==1 and r.document==before
    r.load_result(result);assert r.item_import.plan['confirmed'] and r.item_import.table.item(0,1).text().splitlines()[0]=='SYNTHETIC-PRINTED'


def test_model_parameters_scoped_and_no_unsupported_parameters(review_case):
    app,win,r,_,_=review_case;c=win.model_center;p=c.parameters
    p.model.setText('gemini-2.5-flash');p.output.setValue(2048);p.input_rate.setText('0.30');p.output_rate.setText('2.50');p.ack.setChecked(True);p.save()
    assert p.current('gemini-2.5-flash')['output']==2048 and r.ai_settings.ledger.settings('1').max_output_tokens==2048
    body=synthetic_body('image','gemini-2.5-flash',2048)
    assert body['generationConfig']['maxOutputTokens']==2048 and body['generationConfig']['temperature']==0
    assert not p.temperature.isEnabled() and not p.penalty.isEnabled() and 'presencePenalty' not in body['generationConfig']
    assert c.tabs.count()>=1 and not hasattr(c, 'developer_area')   # 开发者诊断已移除
    win.company_box.setEditText('SYNTHETIC PARAM B');win._activate_company();assert not c.parameters.current('gemini-2.5-flash')


def test_page_loading_never_reads_vault(review_case,monkeypatch):
    _,win,r,_,_=review_case
    def forbidden(*_):pytest.fail('UI must not read a credential during page loading')
    monkeypatch.setattr(r.ai_settings.vault,'get',forbidden)
    for _ in range(2):win.model_center.company_changed();r.ai_settings.refresh()
    profiles = win.model_center.store.profiles('1')
    assert len(profiles)==10 and all(p['kind']!='groq' for p in profiles)   # 纯文本平台不登记


def test_real_platform_status_not_implied_by_metadata_or_simulation(review_case):
    _,win,_,_,_=review_case;c=win.model_center
    c.store.verified('1','gemini',simulated=True);c.show_stages({})
    assert c.stage_table.rowCount()==8 and '模拟' in c.stage_table.item(0,1).text()
    assert c.stage_table.item(7,1).text()=='未选择'
    with pytest.raises(ValueError):c.store.apply_platform('1','gemini')


def test_discovery_is_not_recent_capability_test(tmp_path):
    catalog=CatalogStore(tmp_path/'synthetic-catalog.sqlite3')
    ident=catalog.experiment('1','gemini','synthetic-model','discover',10,'0')
    catalog.finish(ident,'succeeded',{},'0')
    assert catalog.last_test('1','gemini','synthetic-model') is None
    ident=catalog.experiment('1','gemini','synthetic-model','image',10,'0')
    assert catalog.last_test('1','gemini','synthetic-model') is None
    catalog.finish(ident,'succeeded',{'simulated':True},'0')
    assert catalog.last_test('1','gemini','synthetic-model')


def test_company_namespace_forms_can_represent_same_id_and_registration_is_not_rename(store):
    assert sha256(b'2').hexdigest()[:16]=='d4735e3a265e16ee'
    ident=store.company('SYNTHETIC NAME');assert store.company('synthetic name')==ident
    other=store.company('SYNTHETIC RENAMED');assert other!=ident and len(store.companies())==2

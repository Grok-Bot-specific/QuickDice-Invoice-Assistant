from copy import deepcopy
from pathlib import Path
import pytest
from openpyxl import load_workbook
from quickdice.fast_policy import unit_value,prepare
from quickdice.fast_official import export_printed
from quickdice.export_codes import reserve
from quickdice.domain import StockRule
from test_phase2ba3_official import official

@pytest.mark.parametrize('quantity,unit', [('2 PCS','PCS'),('3 EA','EA'),('2 PKT','PKT'),('303 Hour','Hour'),('2 قطعة','PCS')])
def test_quantity_unit_split(quantity,unit):
    value,source,reason,qty=unit_value(dict(quantity=quantity))
    assert value==unit and source=='printed' and qty==quantity.split()[0]

def test_semantic_unit_and_dimension_safety():
    assert unit_value(dict(quantity='40',original_description='Single ball bearing'))[:2]==('PCS','inferred')
    assert unit_value(dict(quantity='50',original_description='Geotextile 2×70m'))[:2]==(None,'unknown')
    assert unit_value(dict(quantity='50',original_description='Geotextile 2×70m',unit='m',unit_source='inferred',unit_reason='dimensions'))[0] is None
    assert unit_value(dict(quantity='2 PCS',original_uom='PCS'))[3]=='2'
    assert unit_value(dict(quantity='2',original_description='Set screw'))[0] is None

def ready(args,code=None):
    args=deepcopy(args);row=args['payload']['items'][0]
    row.update(source_page=1,code=code,code_status='printed' if code else 'absent')
    args['candidate']['items'][0]['item_code']['value']=code
    return args

def test_absent_code_and_unknown_unit_export_without_approval(official):
    args=ready(official);args['payload']['items'][0]['original_uom']=None
    original=deepcopy(args['candidate']);r=export_printed(**args,fast=True)
    with_file=load_workbook(r['output']);s=with_file.active
    assert s.max_column==17 and s.max_row==2 and s['B2'].value is None and s['J2'].value is None and s['D2'].value==1
    assert r['warnings'] and not r['financial_reviewed'] and args['candidate']==original
    with_file.close()

def test_printed_code_is_literal_and_does_not_allocate(official,store,company):
    args=ready(official,'00-X/7');args['company']=str(company);args['candidate']['company_id']=str(company);args['local']['company_id']=str(company)
    result=export_printed(**args,fast=True,store=store)
    assert result['details'][0]['code']=='00-X/7' and result['code_allocations']==0
    assert export_printed(**args,fast=True,store=store)['reused']
    with store.connection() as db:assert db.execute('SELECT COUNT(*) FROM export_code_reservations').fetchone()[0]==0

@pytest.mark.parametrize('status', ['unreadable','unknown'])
def test_unreadable_never_generates(official,status):
    args=ready(official);args['payload']['items'][0]['code_status']=status
    with pytest.raises(ValueError,match='定向复查'):export_printed(**args,fast=True)

def test_four_ai_rows_survive_two_ocr_rows(official):
    args=ready(official,'SKU');args['candidate']['items']*=4;args['payload']['items']*=4;args['local']['items']*=2
    r=export_printed(**args,fast=True)
    assert r['rows']==4 and len(r['details'])==4

def test_translation_preserves_technical_symbols_and_original(official):
    args=ready(official,'SKU');args['payload']['items'][0].update(original_description='نسيج 2×70m',english_description='Geotextile 2×70m')
    before=deepcopy(args['payload']);r=export_printed(**args,fast=True)
    b=load_workbook(r['output']);assert b.active['C2'].value=='Geotextile 2×70m';b.close()
    assert args['payload']==before

def test_model_combined_code_is_used_without_prefix_guess(official):
    args=ready(official,'PART-01');args['payload']['items'][0].update(original_description='PART-01 / Bearing 608',english_description='Bearing 608',code_evidence='Product Code & Description: PART-01 / Bearing 608')
    r=export_printed(**args,fast=True);assert r['details'][0]['code']=='PART-01'
    args=ready(official);args['payload']['items'][0]['english_description']='ABC-123 Bearing'
    assert export_printed(**args,fast=True)['details'][0]['code'] is None

def test_production_reservations_idempotent_isolated_versioned(store,company):
    store.save_stock_rules(company,[StockRule('Goods',True,'',''),StockRule('Material',False,'Goods','M-0001')])
    candidate={'items':['unchanged']};details=[{'row':1,'code_source':'absent','code':None}]
    first=reserve(store,company,'document',candidate,details,'Material')
    assert first=={1:'M-0001'}==reserve(store,company,'document',candidate,details,'Material')
    assert store.stock_rules(company)[1]['next_offset']==0
    with pytest.raises(ValueError,match='不同版本'):reserve(store,company,'document',{'changed':True},details,'Material')
    assert reserve(store,company,'other',candidate,details,'Material')=={1:'M-0002'}
    second=store.company('Another company');store.save_stock_rules(second,[StockRule('Goods',True,'',''),StockRule('Material',False,'Goods','M-0001')])
    assert reserve(store,second,'document',candidate,details,'Material')=={1:'M-0001'}

def test_bad_critical_field_never_allocates(official,store,company):
    args=ready(official);args['payload']['items'][0]['unit_price']=None
    with pytest.raises(ValueError,match='Unit Price'):export_printed(**args,fast=True,store=store)

def test_repeat_file_integrity_and_no_extra_business_columns(official):
    args=ready(official);r=export_printed(**args,fast=True);assert export_printed(**args,fast=True)['output']==r['output']
    b=load_workbook(r['output']);s=b.active
    assert all(s.cell(2,c).value is None for c in (6,7,8,9,11,12,13,14,15,16))
    s['E2']=99;b.save(r['output']);b.close()
    with pytest.raises(ValueError):export_printed(**args,fast=True)

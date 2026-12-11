"""a5: controlled financial data; real SKU evidence is never a financial approval."""
from copy import deepcopy
from pathlib import Path
import hashlib,json
import pytest
from openpyxl import load_workbook
from quickdice.domain import StockRule,increment_code
from quickdice.storage import Store
from quickdice.review_export import export_review,preview_codes,signature
from quickdice.code_resolution import resolve,code_signature
from quickdice.ocr.tables import _role,items_from_table,extract_tables
from quickdice.ocr.pipeline import hydrate_page
from quickdice.ocr.schema import Token
from test_patch_a4 import export_case
from test_ocr_review_ui import review_case

ROOT=Path(__file__).resolve().parents[1]

def confirm(rows):
    for row in rows:row['confirmation']=dict(reviewer='SYNTHETIC QA REVIEWER',signature=signature(row['values']),code_signature=code_signature(row))

def printed(row,value):
    row['values']['item_code']=value;row['code_choice']={};row['code_context']=dict(value=value,candidates=[value],presence='column_present',evidence=[dict(page=1,box=[.8,.6,.9,.65],text=value,provider='synthetic')])

@pytest.mark.parametrize('start',['MAMD-00235','MTRL-07894','GS0001'])
def test_new_sequence_edit_preview_save_and_format(export_case,start):
    store,company,_,_,_,_=export_case
    rules=[StockRule(r['name'],bool(r['enabled']),r['replacement'],r['start_code']) for r in store.stock_rules(company)]
    before=store.stock_rules(company)[0]['version'];rules[0]=StockRule('Goods',False,'Material',start)
    changes=store.preview_stock_rules(company,rules)
    assert store.stock_rules(company)[0]['version']==before
    store.save_stock_rules(company,rules)
    saved=Store(store.path).stock_rules(company)[0]
    assert saved['start_code']==start and saved['next_offset']==0
    assert increment_code(start,1).startswith(start[:-len(start.split('-')[-1])]) if '-' in start else increment_code(start,1)=='GS0002'

def test_future_version_retains_old_reservations_and_restart(export_case):
    store,company,config,source,digest,rows=export_case
    export_review(store,company,config,source,digest,'REV',rows)
    with store.connection() as db:before=[tuple(r) for r in db.execute('SELECT * FROM code_allocations')]
    rules=[StockRule(r['name'],bool(r['enabled']),r['replacement'],r['start_code']) for r in store.stock_rules(company)]
    rules[0]=StockRule('Goods',False,'Material','MAMD-00235');store.save_stock_rules(company,rules)
    reopened=Store(store.path);task=reopened.tasks(company)[0]['id']
    assert reopened.allocate_stock(company,task,rows[0]['allocation_key'],'Goods',binding=dict(revision='REV',signature=signature(rows[0]['values'])))==('Material','MTRL-07894')
    assert reopened.allocate_stock(company,task,'future','Goods')==('Material','MAMD-00235')
    with reopened.connection() as db:
        assert [tuple(r) for r in db.execute('SELECT * FROM code_allocations LIMIT 2')]==before
        versions=[tuple(r) for r in db.execute("SELECT start_code,next_offset FROM stock_rule_versions WHERE company_id=? AND name='Goods' ORDER BY version",(company,))]
        assert ('MTRL-07894',2) in versions and versions[-1]==('MAMD-00235',1)

def test_future_range_conflict_across_groups_rolls_back_versions(export_case):
    store,company,config,source,digest,rows=export_case;export_review(store,company,config,source,digest,'REV',rows)
    before=store.stock_rules(company)
    rules=[StockRule(r['name'],bool(r['enabled']),r['replacement'],r['start_code']) for r in before]
    rules[0]=StockRule('Goods',False,'Material','FUTURE-0001');rules[1]=StockRule('Services',False,'Material','FUTURE-0005')
    with pytest.raises(ValueError,match='冲突'):store.save_stock_rules(company,rules)
    assert store.stock_rules(company)==before

def test_printed_code_priority_and_only_missing_rows_allocate(export_case):
    store,company,config,source,digest,rows=export_case;printed(rows[0],'Ab-0007');confirm(rows)
    for _ in range(3):
        previews=preview_codes(store,company,rows);assert previews[0]['code']=='Ab-0007' and previews[1]['code']=='MTRL-07894'
    assert store.stock_rules(company)[0]['next_offset']==0
    result=export_review(store,company,config,source,digest,'REV',rows)
    book=load_workbook(result['path']);assert [book.active.cell(r,2).value for r in (2,3)]==['Ab-0007','MTRL-07894'];book.close()
    export_review(store,company,config,source,digest,'REV',rows)
    assert store.stock_rules(company)[0]['next_offset']==1

def test_unreadable_column_and_unknown_absence_cannot_generate(export_case):
    store,company,config,source,digest,rows=export_case;rows[1]['code_choice']={};rows[1]['code_context']=dict(presence='column_present');confirm(rows)
    assert '不可读取' in preview_codes(store,company,rows)[1]['error']
    with pytest.raises(ValueError,match='不可读取'):export_review(store,company,config,source,digest,'REV',rows)
    assert store.stock_rules(company)[0]['next_offset']==0
    rows[1]['code_context']={};confirm(rows)
    with pytest.raises(ValueError,match='是否有 Code'):export_review(store,company,config,source,digest,'REV',rows)

def test_conflicting_candidates_require_explicit_selection(export_case):
    store,company,config,source,digest,rows=export_case;printed(rows[0],'SKU-1');rows[0]['code_context']['candidates'].append('SKU-l');confirm(rows)
    with pytest.raises(ValueError,match='冲突候选'):export_review(store,company,config,source,digest,'REV',rows)
    rows[0]['code_choice']=dict(mode='printed',value='SKU-l',reason='Synthetic conflict deliberately resolved',reviewer='SYNTHETIC QA');confirm(rows)
    result=export_review(store,company,config,source,digest,'REV',rows)
    book=load_workbook(result['path']);assert book.active['B2'].value=='SKU-l';book.close()
    assert rows[0]['code_context']['candidates']==['SKU-1','SKU-l']

def test_adopting_printed_code_voids_but_never_recycles_old_gscode(export_case):
    store,company,config,source,digest,rows=export_case;export_review(store,company,config,source,digest,'REV',rows)
    printed(rows[0],'Actual-SKU-7');confirm(rows);export_review(store,company,config,source,digest,'REV',rows)
    task=store.tasks(company)[0]['id']
    with store.connection() as db:
        assert db.execute('SELECT code FROM code_allocations WHERE item_key=?',(rows[0]['allocation_key'],)).fetchone()[0]=='MTRL-07894'
        assert db.execute('SELECT status FROM code_allocation_status WHERE item_key=?',(rows[0]['allocation_key'],)).fetchone()[0]=='voided'
    with pytest.raises(ValueError,match='停用'):store.allocate_stock(company,task,rows[0]['allocation_key'],'Goods')
    assert store.stock_rules(company)[0]['next_offset']==2

def test_absent_enabled_group_has_no_invented_code(export_case):
    store,company,config,source,digest,rows=export_case
    rows[0]['group']='Material';confirm(rows)
    assert preview_codes(store,company,rows)[0]['code']==''
    with pytest.raises(ValueError,match='没有有效生成规则'):export_review(store,company,config,source,digest,'REV',rows)
    assert store.stock_rules(company)[0]['next_offset']==0

def test_manual_final_code_history_does_not_change_ocr(review_case):
    _,_,r,result,_=review_case;panel=r.item_import;before=result.read_bytes();original=deepcopy(r.document)
    first=dict(mode='manual',value='My-Exact-0001',reviewer='SYNTHETIC QA',reason='Synthetic original-image verification')
    panel.apply_code_choice(panel.row_ids[0],first);panel.apply_code_choice(panel.row_ids[0],dict(first,value='My-Exact-0002',reason='Synthetic correction'))
    assert r.document==original and result.read_bytes()==before
    assert panel.plan['code_history'][-1]['before']['value']=='My-Exact-0001'
    assert panel.plan['code_history'][-1]['after']['value']=='My-Exact-0002' and panel.plan['code_history'][-1]['time']
    assert panel.table.item(0,1).text().splitlines()==['My-Exact-0002','人工填写']

@pytest.mark.parametrize('header',['Code','Code (SKU)','Item Code','Product Code','رمز الصنف','كود المنتج'])
def test_code_headers(header):assert _role(header)=='item_code'

def test_code_not_guessed_from_description_or_serial():
    token=lambda text,x:Token(text,[x,.3,x+.08,.33],.95,'synthetic',1)
    table=dict(columns=[dict(index=i,role=role) for i,role in enumerate(['description','quantity','unit_price','item_code'])],rows=[dict(cells={0:[token('Model-12345',.1)],1:[token('2',.4)],2:[token('10',.6)]})],issues=[])
    item=items_from_table(table)[0]
    assert item['item_code'].value is None and item['item_code'].presence=='column_present'


def test_code_decision_changes_require_new_row_confirmation(export_case):
    store,company,config,source,digest,rows=export_case
    rows[0]['code_choice']=dict(mode='manual',value='NEW-SKU',reviewer='SYNTHETIC QA',reason='Changed source')
    with pytest.raises(ValueError,match='未重新核对'):export_review(store,company,config,source,digest,'REV',rows)
    assert store.stock_rules(company)[0]['next_offset']==0

def test_printed_codes_and_versions_are_company_isolated(export_case):
    store,company,config,source,digest,rows=export_case;printed(rows[0],'Company-A-SKU');confirm(rows);export_review(store,company,config,source,digest,'REV',rows)
    other=store.company('SYNTHETIC COMPANY B')
    assert all(r['next_offset']==0 for r in store.stock_rules(other))
    with store.connection() as db:assert db.execute('SELECT COUNT(*) FROM review_code_adoptions WHERE company_id=?',(other,)).fetchone()[0]==0
    assert store.stock_rules(company)[0]['next_offset']==1

def test_legacy_migration_preserves_allocations_and_version_one(tmp_path):
    import sqlite3
    from quickdice.storage import SCHEMA
    path=tmp_path/'legacy.sqlite3'
    with sqlite3.connect(path) as db:
        db.executescript(SCHEMA)
        db.execute("INSERT INTO companies VALUES (1,'SYNTHETIC LEGACY','{}','legacy')")
        db.executemany('INSERT INTO stock_rules VALUES (?,?,?,?,?,?)',[(1,'Goods',0,'Material','GS0001',1),(1,'Material',1,'','',0)])
        db.execute("INSERT INTO tasks(id,company_id,scan_root,source,relative_path,fingerprint,cost_center,status,created_at,updated_at) VALUES ('legacy-task',1,'root','synthetic.pdf','synthetic.pdf','sha','cc','QUEUED','legacy','legacy')")
        db.execute("INSERT INTO code_allocations VALUES (1,'DRY_RUN','legacy-task','line','Goods','Material','GS0001')")
        before=db.execute('SELECT * FROM code_allocations').fetchall()
    migrated=Store(path)
    assert migrated.allocate_stock(1,'legacy-task','line','Goods')==('Material','GS0001')
    assert migrated.allocate_stock(1,'legacy-task','future','Goods')==('Material','GS0002')
    with migrated.connection() as db:
        assert tuple(db.execute("SELECT * FROM code_allocations WHERE item_key='line'").fetchone())==before[0]
        assert db.execute("SELECT version FROM code_allocation_versions WHERE item_key='line'").fetchone()[0]==1

@pytest.mark.parametrize('code',['000007','Ab-cD_004','=1+2','١٢-٠٠٧'])
def test_printed_code_exact_characters_and_excel_string_safety(export_case,code):
    store,company,config,source,digest,rows=export_case
    printed(rows[0],code);confirm(rows)
    result=export_review(store,company,config,source,digest,'REV',rows[:1])
    book=load_workbook(result['path']);cell=book.active['B2'];assert cell.value==code and cell.data_type=='s';book.close()
    assert store.stock_rules(company)[0]['next_offset']==0

def test_direct_allocator_cannot_reuse_printed_adoption(export_case):
    store,company,config,source,digest,rows=export_case
    printed(rows[0],'MTRL-07894');confirm(rows);export_review(store,company,config,source,digest,'REV',rows[:1])
    task=store.tasks(company)[0]['id']
    with pytest.raises(ValueError,match='票面/人工'):store.allocate_stock(company,task,'other-row','Goods')
    assert store.stock_rules(company)[0]['next_offset']==0

def test_code_ocr_does_not_normalize_arabic_digits():
    token=lambda text:Token(text,[.1,.3,.2,.33],.95,'synthetic',1)
    table=dict(columns=[dict(index=i,role=role) for i,role in enumerate(['description','quantity','unit_price','item_code'])],rows=[dict(cells={0:[token('SYNTHETIC')],1:[token('2')],2:[token('10')],3:[token('١٢-٠٠٧')]})],issues=[])
    item=items_from_table(table)[0];assert item['item_code'].value=='١٢-٠٠٧' and item['item_code'].evidence[0].text=='١٢-٠٠٧'

def test_failed_result_load_cannot_mix_new_pdf_with_old_codes(review_case,monkeypatch):
    _,_,r,result,_=review_case;before=result.read_bytes()
    def broken(*_):raise ValueError('SYNTHETIC controlled review-load failure')
    monkeypatch.setattr(r.truth,'load',broken);r.load_result(result)
    assert r.document is None and r.items.rowCount()==0 and r.item_import.table.rowCount()==0
    assert result.read_bytes()==before and 'controlled review-load failure' in r.status.text()

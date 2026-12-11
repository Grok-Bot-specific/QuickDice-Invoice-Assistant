"""Synthetic test inputs: preflight is read-only and never approves a real invoice."""
from hashlib import sha256
from pathlib import Path
from openpyxl import Workbook
from quickdice.domain import CompanyConfig
from quickdice.excel import HEADERS
from quickdice.review_preflight import check
from quickdice.storage import Store
from quickdice.review_export import signature
from quickdice.code_resolution import code_signature


def test_unconfirmed_invoice_is_blocked_without_allocating_codes(tmp_path):
    root=tmp_path/'invoices';root.mkdir();source=root/'synthetic.pdf';source.write_bytes(b'SYNTHETIC PDF')
    template=tmp_path/'template.xlsx';book=Workbook();book.active.append(HEADERS);book.save(template);book.close()
    output=tmp_path/'out';output.mkdir();store=Store(tmp_path/'data.sqlite3');company=store.company('SYNTHETIC')
    config=CompanyConfig(invoice_root=str(root),output_root=str(output),template_path=str(template))
    doc=dict(company_id=str(company),source_pdf=str(source),sha256=sha256(source.read_bytes()).hexdigest(),pages=[],items=[])
    before=[r['next_offset'] for r in store.stock_rules(company)]
    issues=check(store,company,config,doc,{'sha256':doc['sha256'],'fields':{},'items':[]},[])
    assert {'supplier_invoice_no','invoice_date','row_count'} <= {i['field'] for i in issues}
    assert [r['next_offset'] for r in store.stock_rules(company)]==before
    with store.connection() as db:assert db.execute('select count(*) from code_allocations').fetchone()[0]==0
    assert list(output.iterdir())==[]


def test_company_and_document_hash_fail_closed(tmp_path):
    doc={'company_id':'A','source_pdf':str(tmp_path/'missing.pdf'),'sha256':'0'*64}
    assert check(None,'B',None,doc,None,[])==[dict(field='company',row=None,reason='发票不属于当前公司')]


def test_synthetic_located_confirmation_then_edit_requires_review_again(tmp_path):
    root=tmp_path/'in';root.mkdir();source=root/'synthetic.pdf';source.write_bytes(b'SYNTHETIC')
    template=tmp_path/'template.xlsx';book=Workbook();book.active.append(HEADERS);book.save(template);book.close()
    output=tmp_path/'out';output.mkdir();store=Store(tmp_path/'db.sqlite3');company=store.company('SYNTHETIC')
    config=CompanyConfig(invoice_root=str(root),output_root=str(output),template_path=str(template))
    digest=sha256(source.read_bytes()).hexdigest();doc=dict(company_id=str(company),source_pdf=str(source),sha256=digest,pages=[{'number':1}],items=[{}])
    def cell(value):return dict(value=value,confirmed=True,reviewer='SYNTHETIC QA',confirmed_at='2026-01-01',confirmation_source='human_annotation_ui',page_confirmed=True,source_sha256=digest,page=1,bbox=[.1,.1,.2,.2])
    from quickdice.review_preflight import HEADERS as FIELD_NAMES
    truth={'sha256':digest,'fields':{k:cell('synthetic') for k in FIELD_NAMES},'row_count':dict(value=1,confirmed=True,reviewer='SYNTHETIC QA',confirmed_at='2026-01-01'),
           'items':[{k:cell(v) for k,v in {'__row__':'row','description':'SYNTHETIC ITEM','quantity':'2','unit_price':'3.5','uom':'EA','line_amount':'7','vat':'1.05','item_code':'0001-A'}.items()}]}
    values=dict(description='SYNTHETIC ITEM',quantity='2',unit_price='3.5',uom='EA',unit='EA',item_code='0001-A',line_amount='7',vat='1.05')
    row=dict(id='0',values=values,code_context={'value':'0001-A','candidates':['0001-A']},code_choice={},group='Goods',allocation_key='SYNTHETIC-ROW')
    row['confirmation']=dict(reviewer='SYNTHETIC QA',time='2026-01-01',signature=signature(values),code_signature=code_signature(row))
    assert check(store,company,config,doc,truth,[row])==[]
    row['values']['quantity']='3'
    assert {'quantity','row_confirmation'} <= {issue['field'] for issue in check(store,company,config,doc,truth,[row])}
    with store.connection() as db:assert db.execute('select count(*) from code_allocations').fetchone()[0]==0
    assert list(output.iterdir())==[]

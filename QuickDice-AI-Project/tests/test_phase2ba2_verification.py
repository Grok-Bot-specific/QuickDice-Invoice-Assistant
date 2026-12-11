"""All verification fixtures are synthetic and never represent financial approval."""
from hashlib import sha256
import io
from pathlib import Path
import pymupdf
from PIL import Image
from quickdice.ocr.machine_verification import verify_cell,MachineProofStore
from quickdice.vision.ledger import VisionLedger
from quickdice.domain import InvoiceItem
from quickdice.excel import export_items
from decimal import Decimal
from openpyxl import load_workbook
import pytest


def make_pdf(path,scanned=False):
    doc=pymupdf.open();page=doc.new_page(width=300,height=200)
    page.insert_text((100,50),'Code');page.insert_text((30,100),'1');page.insert_text((100,100),'AB-123')
    if scanned:
        buf=io.BytesIO();Image.new('RGB',(20,20),'white').save(buf,format='PNG')
        page.insert_image(pymupdf.Rect(200,120,250,170),stream=buf.getvalue())
    doc.save(path);doc.close()


def arguments(path):
    return dict(pdf=path,company='TEST',document_company='TEST',document_sha=sha256(path.read_bytes()).hexdigest(),page=1,field='item_code',value='AB-123',
                cell_bbox=[90,80,180,110],header_bbox=[90,30,180,60],header_text='Code',row_bbox=[10,70,250,120],
                row_anchor_bbox=[10,70,80,110],row_anchor='1',candidates=[{'provider':'ocr-a','model':'synthetic-a','value':'AB-123'},{'provider':'vision-b','model':'synthetic-b','value':'AB-123'}])


def test_visible_pdf_proof_is_independent_and_does_not_claim_human(tmp_path):
    path=tmp_path/'fixture.pdf';make_pdf(path);result=verify_cell(**arguments(path))
    assert result['status']=='machine_verified' and not result['human_confirmed'] and result['evidence']['header_text']=='Code'


def test_agreement_without_visible_pdf_or_matching_company_never_verifies(tmp_path):
    path=tmp_path/'scanned.pdf';make_pdf(path,True);args=arguments(path)
    assert verify_cell(**args)['status']=='needs_review'
    args['document_company']='OTHER';assert verify_cell(**args)['status']=='needs_review'


def test_conflicts_and_o_zero_uncertainty_never_verify(tmp_path):
    path=tmp_path/'fixture.pdf';make_pdf(path);args=arguments(path)
    args['candidates'][1]['value']='AB-124';assert verify_cell(**args)['status']=='needs_review'
    args['value']='AB-0O';assert verify_cell(**args)['status']=='needs_review'


def test_absence_and_wrong_column_are_not_verified(tmp_path):
    path=tmp_path/'fixture.pdf';make_pdf(path);args=arguments(path)
    args['value']=None;assert verify_cell(**args)['status']=='needs_review'
    args=arguments(path);args['field']='unit_price';assert verify_cell(**args)['status']=='needs_review'


def test_cross_page_row_without_matching_header_and_anchor_is_unresolved(tmp_path):
    path=tmp_path/'two-pages.pdf';doc=pymupdf.open();first=doc.new_page(width=300,height=200)
    first.insert_text((100,50),'Code');first.insert_text((30,100),'1')
    second=doc.new_page(width=300,height=200);second.insert_text((100,100),'AB-123')
    doc.save(path);doc.close();args=arguments(path);args['page']=2
    assert verify_cell(**args)['status']=='needs_review'


def test_model_index_namespace_includes_sha_batch_provider_and_model(tmp_path):
    ledger=VisionLedger(tmp_path/'vision.sqlite3')
    for sha,provider,model in [('one','gemini','m1'),('two','gemini','m1'),('one','gemini','m2'),('one','deepseek','m1')]:
        ledger.index_result('A',sha,'batch',provider,model,tmp_path/(sha+provider+model))
    assert len(ledger.results('A','one'))==3 and len(ledger.results('A','two'))==1
    ledger.index_result('B','one','batch','gemini','m1',tmp_path/'company-b')
    assert len(ledger.results('B','one'))==1 and len(ledger.results('A','one'))==3


def test_machine_audit_persists_separately_and_never_creates_human_signature(tmp_path):
    path=tmp_path/'synthetic.pdf';make_pdf(path);args=arguments(path)
    store=MachineProofStore(tmp_path/'machine.sqlite3');result=store.check_and_record(**args)
    reopened=MachineProofStore(tmp_path/'machine.sqlite3');records=reopened.results('TEST',args['document_sha'])
    assert records==[result] and records[0]['status']=='machine_verified' and records[0]['human_confirmed'] is False
    assert reopened.results('OTHER',args['document_sha'])==[]


def test_blank_unit_is_opt_in_and_preserved_in_synthetic_excel(tmp_path):
    path=tmp_path/'unit.xlsx';item=InvoiceItem('synthetic','EA',Decimal('2.50'),'',Decimal('2'),code='A-1')
    with pytest.raises(ValueError):export_items(path,[item])
    export_items(path,[item],allow_empty_unit=True)
    book=load_workbook(path);assert book.active['J2'].value is None;book.close()

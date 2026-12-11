"""Synthetic unit fixtures only; real-PDF benchmarks live under docs/phase2a."""
from dataclasses import asdict
from hashlib import sha256
import io
import json
from pathlib import Path
import numpy as np
from PIL import Image
import pymupdf as fitz
import pytest
from quickdice.ocr.schema import PageKind, Token, PageResult, Value
from quickdice.ocr.document import analyze_page, render, text_reasonable, enhance, restore_boxes
from quickdice.ocr.extraction import decimal_value, date_candidates, extract_invoice, extract_items
from quickdice.ocr.evaluation import evaluate
from quickdice.ocr.pipeline import RecognitionPipeline, atomic_json, hydrate_page
from quickdice.ocr.repository import ReviewRepository


def tok(text,box=(.1,.2,.4,.22),page=1):return Token(text,list(box),.9,'synthetic-unit-fixture',page)


@pytest.mark.parametrize('text,value',[('١٬٢٣٤٫٥٠','1234.50'),('1,234.50','1234.50'),('0','0'),('12.O0',None),('',None),('15%',None)])
def test_decimal_never_defaults_failed_numbers_to_zero(text,value):assert decimal_value(text)==value


def test_ambiguous_dates_preserve_candidates():
    assert date_candidates('04/10/2026')==['2026-10-04','2026-04-10']
    assert date_candidates('04-Oct-2026')==['2026-10-04']
    assert date_candidates('2026-02-31')==[]


def test_arabic_digits_iso_dates():assert date_candidates('٢٠٢٦-١٠-٠٤')==['2026-10-04']


def test_text_plausibility():
    assert text_reasonable('Invoice no ABC-123. VAT number 123456789. Company example limited.')
    assert not text_reasonable('\ufffd'*100)
    assert not text_reasonable('X')


def test_page_analysis_mixed_and_logo():
    doc=fitz.open();page=doc.new_page()
    page.insert_text((40,40),'Invoice number ABC-123 Company example limited VAT amount 12.00')
    image=Image.new('RGB',(300,300),'white');stream=io.BytesIO();image.save(stream,format='PNG')
    page.insert_image(fitz.Rect(20,80,60,120),stream=stream.getvalue())
    assert analyze_page(page)[0]==PageKind.TEXT
    page.insert_image(fitz.Rect(20,150,500,700),stream=stream.getvalue())
    assert analyze_page(page)[0]==PageKind.MIXED
    assert render(page,150).width>1000
    doc.close()


def test_scanned_and_empty_page():
    doc=fitz.open();page=doc.new_page()
    assert analyze_page(page)[0]==PageKind.LOW_QUALITY
    image=Image.new('RGB',(100,200),'gray');stream=io.BytesIO();image.save(stream,format='PNG')
    page.insert_image(page.rect,stream=stream.getvalue())
    assert analyze_page(page)[0]==PageKind.SCANNED
    doc.close()


def test_enhance_does_not_mutate_input():
    image=Image.new('RGB',(80,80),(200,200,200));before=image.tobytes()
    result=enhance(image)
    assert image.tobytes()==before and result is not image and result.size==image.size


def test_inverse_geometry():
    matrix=np.array([[0,1,0],[-1,0,200],[0,0,1]])
    t=tok('test',(.1,.2,.3,.4))
    restored=restore_boxes([t],matrix,(200,100),(100,200))[0]
    assert restored.box==pytest.approx([.6,.1,.8,.3])


def test_missing_fields_never_invented_and_voucher_absent():
    p=PageResult(1,'Scanned PDF',100,200,'synthetic.png',tokens=[])
    invoice=extract_invoice('ABC 2026-10-4.pdf','hash','c',[p])
    assert invoice.fields['invoice_date'].value is None
    assert invoice.filename_candidates['dates']==['2026-10-04']
    assert invoice.purchase_voucher_no is None and not invoice.simulated
    assert invoice.items==[] and invoice.status=='needs_review'


def test_two_vats_cannot_be_silently_assigned():
    p=PageResult(1,'Scanned PDF',100,200,'',tokens=[tok('375239681407523'),tok('341869325704183')])
    invoice=extract_invoice('doc.pdf','h','1',[p])
    assert invoice.fields['supplier_vat_number'].value is None
    assert len(invoice.fields['supplier_vat_number'].candidates)==2


def test_no_filename_override():
    p=PageResult(1,'Scanned PDF',100,200,'',tokens=[tok('Invoice Number: REAL-123')])
    invoice=extract_invoice('#FAKE-999 2026-10-4.pdf','h','1',[p])
    assert invoice.fields['supplier_invoice_no'].value=='REAL-123'
    assert '文件名与 PDF 发票号候选不一致' in invoice.issues


def test_template_independent_header_columns():
    tokens=[tok('Description',(.1,.3,.3,.32)),tok('Quantity',(.45,.3,.55,.32)),tok('Unit Price',(.65,.3,.75,.32)),
            tok('Test service',(.1,.4,.3,.42)),tok('2 PCS',(.45,.4,.55,.42)),tok('10.50',(.65,.4,.75,.42)),
            tok('Total Amount',(.1,.6,.3,.62))]
    items=extract_items([PageResult(1,'Scanned PDF',100,200,'',tokens=tokens)])
    assert len(items)==1 and items[0]['quantity'].value=='2' and items[0]['uom'].value=='PCS'
    assert items[0]['vat'].value is None


def test_page_roundtrip():
    p=PageResult(1,'Scanned PDF',100,200,'',tokens=[tok('a')])
    assert hydrate_page(asdict(p)).tokens==p.tokens


def test_page_rows_never_merge_across_pages():
    from quickdice.ocr.extraction import rows
    assert len(rows([tok('page1',page=1),tok('page2',page=2)]))==2


def test_vat_percentage_is_not_invoice_vat_amount():
    p=PageResult(1,'Scanned PDF',100,200,'',tokens=[tok('Total of VAT (15%) 48.03')])
    invoice=extract_invoice('doc.pdf','hash','company',[p])
    assert invoice.fields['vat_amount'].value=='48.03'


def test_supplier_region_does_not_copy_buyer_vat():
    tokens=[tok('Our Details:',(.1,.1,.3,.12)),tok('Name: Fixture Supplier Ltd',(.1,.15,.5,.17)),
        tok('VAT Number: 375239681407523',(.1,.2,.5,.22)),tok('Client Details:',(.1,.3,.3,.32)),
        tok('VAT Number: 341869325704183',(.1,.35,.5,.37))]
    invoice=extract_invoice('doc.pdf','hash','company',[PageResult(1,'Scanned PDF',100,200,'',tokens=tokens)])
    assert invoice.fields['supplier_vat_number'].value=='375239681407523'
    assert invoice.fields['supplier_name'].value=='Fixture Supplier Ltd'


def test_audit_is_company_isolated_and_keeps_original(tmp_path):
    repo=ReviewRepository(tmp_path/'audit.sqlite3')
    original=asdict(Value('raw',evidence=[tok('raw')]))
    repo.correct('a','sha','invoice_total',original,'raw','12.34','checked original PDF')
    assert repo.corrections('b','sha')==[]
    row=repo.corrections('a','sha')[0]
    assert json.loads(row['original_json'])==original and row['after_value']=='12.34'
    with pytest.raises(ValueError):repo.correct('a','sha','key',original,'x','y','')
    repo.save_settings('a',{'provider':'tesseract'})
    assert repo.settings('b')=={} and repo.settings('a')['provider']=='tesseract'


def test_accuracy_rejects_unconfirmed_or_different_pdf():
    with pytest.raises(ValueError):evaluate({'sha256':'x'},{'sha256':'x','confirmed':False})
    with pytest.raises(ValueError):evaluate({'sha256':'x'},{'sha256':'y','confirmed':True})


def test_accuracy_counts_missing_and_extra_lines():
    predicted=dict(sha256='x',pages=[{'number':1}],fields={'invoice_total':{'value':'100.0'}},items=[])
    truth=dict(sha256='x',confirmed=True,reviewer='unit fixture',fields={'invoice_total':{'value':'100.00','confirmed':True},'invoice_date':{'value':'2026-10-04','confirmed':True}},items_confirmed=True,items=[{'description':'missing line'}])
    truth['items']=[{'description':{'value':'missing line','confirmed':True}}]
    for cell in [*truth['fields'].values(),truth['items'][0]['description']]:cell.update(reviewer='unit fixture',confirmed_at='2026-10-26T00:00:00+03:00',confirmation_source='human_annotation_ui',page_confirmed=True,source_sha256='x',page=1,bbox=[.1,.1,.2,.2])
    result=evaluate(predicted,truth)
    assert result['field_accuracy']==.5 and result['exact_line_accuracy']==0


class FakeProvider:
    name='synthetic-unit-fixture';fingerprint='unit-fixture-v1'
    def __init__(self):self.calls=0
    def recognize(self,image,page):
        self.calls+=1
        return [tok('Invoice Number: UNIT-123',page=page)]+[tok('fixture',(.1,.3+i*.01,.3,.31+i*.01),page) for i in range(12)]


@pytest.fixture
def fixture_pdf(tmp_path):
    root=tmp_path/'source';root.mkdir()
    image=Image.new('RGB',(200,300),'white');stream=io.BytesIO();image.save(stream,format='PNG')
    doc=fitz.open();page=doc.new_page(width=200,height=300);page.insert_image(page.rect,stream=stream.getvalue())
    path=root/'fixture.pdf';doc.save(path);doc.close()
    return root,path


def test_pipeline_cache_preserves_original_and_company(monkeypatch,tmp_path,fixture_pdf):
    root,pdf=fixture_pdf;before=sha256(pdf.read_bytes()).hexdigest();fake=FakeProvider()
    monkeypatch.setattr('quickdice.ocr.pipeline.create_provider',lambda *a:fake)
    pipeline=RecognitionPipeline(root,tmp_path/'output','a',preprocess=False)
    result=pipeline.recognize(pdf);second=pipeline.recognize(pdf)
    assert fake.calls==1 and result==second
    assert json.loads(second.read_text('utf-8'))['pages'][0]['cached'] is True
    other=RecognitionPipeline(root,tmp_path/'output','b',preprocess=False).recognize(pdf)
    assert fake.calls==2 and result!=other
    assert sha256(pdf.read_bytes()).hexdigest()==before
    assert 'fixture.pdf.analysis' in str(result)


def test_pipeline_rejects_output_source_overlap(fixture_pdf):
    root,pdf=fixture_pdf
    with pytest.raises(ValueError):RecognitionPipeline(root,root/'bad','a')


def test_pipeline_cancel_before_ocr(monkeypatch,tmp_path,fixture_pdf):
    root,pdf=fixture_pdf;fake=FakeProvider();monkeypatch.setattr('quickdice.ocr.pipeline.create_provider',lambda *a:fake)
    pipeline=RecognitionPipeline(root,tmp_path/'out','a',cancelled=lambda:True)
    with pytest.raises(InterruptedError):pipeline.recognize(pdf)
    assert fake.calls==0


def test_preprocess_executes_on_working_copy(monkeypatch,tmp_path,fixture_pdf):
    root,pdf=fixture_pdf;fake=FakeProvider();monkeypatch.setattr('quickdice.ocr.pipeline.create_provider',lambda *a:fake)
    before=sha256(pdf.read_bytes()).hexdigest()
    result=RecognitionPipeline(root,tmp_path/'out','a',preprocess=True).recognize(pdf)
    data=json.loads(result.read_text('utf-8'))
    assert 'deskew_degrees' in data['pages'][0]['quality']
    assert sha256(pdf.read_bytes()).hexdigest()==before


def test_failed_batch_is_reported_not_success(monkeypatch,tmp_path,fixture_pdf):
    root,pdf=fixture_pdf;fake=FakeProvider();monkeypatch.setattr('quickdice.ocr.pipeline.create_provider',lambda *a:fake)
    (root/'corrupt.pdf').write_bytes(b'not-a-pdf')
    pipeline=RecognitionPipeline(root,tmp_path/'out','a',preprocess=False)
    assert len(pipeline.batch())==1 and len(pipeline.batch_errors)==1


def test_region_boxes_map_back_to_page(monkeypatch,tmp_path,fixture_pdf):
    root,pdf=fixture_pdf;fake=FakeProvider();monkeypatch.setattr('quickdice.ocr.pipeline.create_provider',lambda *a:fake)
    pipeline=RecognitionPipeline(root,tmp_path/'out','a',preprocess=False)
    tokens=pipeline.region(pdf,1,[.2,.3,.6,.7])
    assert .2<tokens[0].box[0]<.6 and .3<tokens[0].box[1]<.7
    with pytest.raises(ValueError):pipeline.region(pdf,1,[1,0,0,1])


def test_interrupted_jobs_recover_only_current_company(tmp_path):
    repo=ReviewRepository(tmp_path/'review.sqlite3')
    repo.job('a','sha','unit.pdf','running');repo.job('b','sha','unit.pdf','running')
    assert repo.recover_interrupted('a')==1
    with repo.connect() as db:
        assert db.execute('SELECT status FROM jobs WHERE company=?',('b',)).fetchone()[0]=='running'


def test_atomic_json_no_partial_result(tmp_path):
    path=tmp_path/'nested/result.json';atomic_json(path,{'unicode':'采购'})
    assert json.loads(path.read_text('utf-8'))=={'unicode':'采购'}
    assert not list(path.parent.glob('*.partial'))

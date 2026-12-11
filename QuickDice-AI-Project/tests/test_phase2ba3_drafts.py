from hashlib import sha256
from pathlib import Path
import pymupdf,pytest
from openpyxl import load_workbook
from quickdice.fast_draft import write_draft
from quickdice.excel import HEADERS
from openpyxl import Workbook


@pytest.fixture
def draft_case(tmp_path):
    root=tmp_path/'in';root.mkdir();folder=root/'centre';folder.mkdir();source=folder/'synthetic.pdf'
    pdf=pymupdf.open();pdf.new_page();pdf.new_page();pdf.save(source);pdf.close()
    template=tmp_path/'template.xlsx';book=Workbook();book.active.append(HEADERS);book.save(template);book.close()
    candidate=dict(company_id='1',sha256=sha256(source.read_bytes()).hexdigest(),simulated=True,provider='gemini',model='SYNTHETIC',selected_pages=[1,2],
                   items=[{k:{'value':v} for k,v in dict(item_code='00-A',description='=SYNTHETIC',quantity='2.500',unit_price='0.125',unit=None).items()}])
    args=dict(company='1',invoice_root=root,output_root=tmp_path/'out',reference_root='',template=template,source=source,candidate=candidate,allow_synthetic=True)
    return args


def test_synthetic_draft_is_explicitly_non_importable_and_idempotent(draft_case):
    r=write_draft(**draft_case);p=Path(r['output']);book=load_workbook(p,data_only=False);s=book.active
    assert r['source_kind']=='合成测试，非真实 API' and not r['complete_for_import'] and not r['reviewed'] and r['code_allocations']==0
    assert s.title=='DRAFT-NOT-FOR-IMPORT' and s.max_column==17 and s.max_row==2
    assert s['B2'].value=='00-A' and s['C2'].value=='=SYNTHETIC' and s['C2'].data_type=='s'
    assert s['D2'].value == 1 and s['J2'].value is None and s['E2'].value==0.125 and s['E2'].number_format=='0.000'
    assert s['Q2'].value==2.5 and s['Q2'].number_format=='0.000';book.close()
    again=write_draft(**draft_case);assert again['reused'] and again['output_sha256']==r['output_sha256']


def test_incomplete_pages_wrong_company_and_synthetic_are_blocked(draft_case):
    args=dict(draft_case);args['candidate']=dict(args['candidate'],selected_pages=[1])
    with pytest.raises(ValueError,match='全部页面'):write_draft(**args)
    args=dict(draft_case,company='2')
    with pytest.raises(ValueError,match='公司'):write_draft(**args)
    args=dict(draft_case,allow_synthetic=False)
    with pytest.raises(ValueError,match='真实性'):write_draft(**args)


def test_no_silent_overwrite_when_output_changed(draft_case):
    r=write_draft(**draft_case);path=Path(r['output']);b=load_workbook(path);b.active['E2']=999;b.save(path);b.close()
    with pytest.raises(ValueError):write_draft(**draft_case)

def test_confirmed_unit_mapping_uses_original_unit_without_number_allocation(draft_case):
    draft_case['candidate']['items'][0]['uom']={'value':'PCS'}
    r=write_draft(**draft_case,mapping_confirmed=True)
    book=load_workbook(r['output']);assert book.active['D2'].value==1 and book.active['J2'].value=='PCS'
    assert r['mapping_confirmed'] and r['code_allocations']==0 and not r['complete_for_import'];book.close()

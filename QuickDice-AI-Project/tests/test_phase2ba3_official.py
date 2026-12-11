from copy import deepcopy
from pathlib import Path
import pytest,pymupdf
from hashlib import sha256
from openpyxl import Workbook,load_workbook
from quickdice.excel import HEADERS
from quickdice.fast_official import export_printed

def cell(value):return {'value':value,'page':1,'evidence':[{'page':1,'box':[.1,.1,.2,.2]}]}

@pytest.fixture
def official(tmp_path):
    root=tmp_path/'source';root.mkdir();pdf=root/'synthetic.pdf';p=pymupdf.open();p.new_page();p.save(pdf);p.close()
    template=tmp_path/'template.xlsx';b=Workbook();b.active.append(HEADERS);b.save(template);b.close()
    values={'item_code':'A-1','description':'ITEM','quantity':'2','unit_price':'3.50','uom':'EA','unit':'EA','line_amount':'7.00'}
    line={k:cell(v) for k,v in values.items()};digest=sha256(pdf.read_bytes()).hexdigest()
    candidate=dict(company_id='1',sha256=digest,simulated=True,provider='gemini',model='synthetic',selected_pages=[1],items=[deepcopy(line)])
    local=dict(company_id='1',sha256=digest,items=[deepcopy(line)],fields={})
    payload=dict(invoice_info={},totals={},items=[dict(code='A-1',original_description='ITEM',english_description='ITEM',quantity='2',unit_price='3.50',original_uom='EA',line_amount='7.00')])
    return dict(company='1',invoice_root=root,output_root=tmp_path/'out',reference_root='',template=template,source=pdf,candidate=candidate,payload=payload,local=local,mapping_confirmed=True,allow_synthetic=True)

def test_printed_code_official_export_is_verified_atomic_and_idempotent(official):
    result=export_printed(**official);again=export_printed(**official)
    assert not result['financial_reviewed'] and result['code_allocations']==0 and again['reused'] and result['output_sha256']==again['output_sha256']
    book=load_workbook(result['output']);sheet=book.active
    assert sheet.max_column==17 and [sheet.cell(2,i).value for i in (1,2,3,4,5,10,17)]==[1,'A-1','ITEM',1,3.5,'EA',2]
    assert all(sheet.cell(2,i).value is None for i in (6,7,8,9,11,12,13,14,15,16));book.close()

def test_official_export_blocks_unknown_code_conflict_and_changed_file(official):
    missing=deepcopy(official);missing['payload']['items'][0]['code']=None
    with pytest.raises(ValueError):export_printed(**missing)
    conflict=deepcopy(official);conflict['payload']['items'][0]['quantity']='99'
    with pytest.raises(ValueError):export_printed(**conflict)
    r=export_printed(**official);book=load_workbook(r['output']);book.active['E2']=99;book.save(r['output']);book.close()
    with pytest.raises(ValueError):export_printed(**official)

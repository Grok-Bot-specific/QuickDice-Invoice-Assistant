from pathlib import Path
import json
import pymupdf,pytest
from openpyxl import Workbook,load_workbook
from quickdice.batch_manifest import scan
from quickdice.excel import HEADERS
from quickdice.fast_ai import NESTED,ITEM_KEYS
from quickdice.fast_live import run
from quickdice.vision.gemini import VisionError

class Vault:
    def __init__(self):self.reads=0
    def get(self,*_):self.reads+=1;return 'SYNTHETIC-KEY-ONLY'

def output():
    doc={k:{field:None for field in fields} for k,fields in NESTED.items()}
    item={k:None for k in ITEM_KEYS};item.update(source_row_no='1',code='00-ABC',original_description='SYNTHETIC',english_description='SYNTHETIC',quantity='2',unit_price='3.50',original_uom='EA',unit='EA',excel_uom=1,source_page=1)
    doc.update(stock_group_suggestion=None,items=[item],discounts=[],filename_suggestion=None,extraction_warnings=[])
    return doc,{'totalTokenCount':4}

@pytest.fixture
def case(tmp_path):
    root=tmp_path/'in';root.mkdir()
    for n in (1,2):
        doc=pymupdf.open();p=doc.new_page();p.insert_text((30,30),'SYNTHETIC '+str(n));doc.save(root/f'{n}.pdf');doc.close()
    template=tmp_path/'template.xlsx';book=Workbook();book.active.append(HEADERS);book.save(template);book.close()
    return dict(manifest=scan(root),company='1',output_root=tmp_path/'out',reference_root='',template=template,profile='gemini',model='synthetic',capabilities={'native_pdf':True},output_limit=1024,prompt='SYNTHETIC PROMPT',rule_fingerprint='rules',vault=Vault(),authorized=True,actor='SYNTHETIC QA',local_results={})

def test_authorization_precedes_vault_and_transport(case):
    calls=[];args=dict(case,authorized=False,transport=lambda *_:calls.append(1))
    with pytest.raises(ValueError):run(**args)
    assert not calls and case['vault'].reads==0

def test_failure_does_not_abort_and_reuse_skips_completed_calls(case):
    calls=[]
    def transport(body,key):
        calls.append(body)
        if len(calls)==1:raise ValueError('synthetic failure')
        return output()
    journal,state=run(**case,transport=transport)
    assert len(calls)==2 and {x['status'] for x in state['files'].values()}=={'failed','draft_not_importable'}
    assert all(x['simulated'] for x in state['files'].values() if x['status']=='draft_not_importable')
    # 失败状态必须可重试（CLAUDE.md §4）：failed 会被重置为 pending 重跑，因此第二次 run
    # 会为它再付一次调用；只有已出结果（draft_not_importable）与 in_flight/indeterminate 才不重发。
    _,again=run(**case,transport=transport);assert len(calls)==3
    assert all(x['simulated'] for x in again['files'].values() if x['status']=='draft_not_importable')
    assert 'SYNTHETIC-KEY-ONLY' not in journal.read_text(encoding='utf8')

def test_missing_draft_recovers_from_cached_result_without_call(case):
    calls=[]
    def transport(*_):calls.append(1);return output()
    _,state=run(**case,transport=transport);assert len(calls)==2
    one=next(iter(state['files'].values()));path=Path(one['draft']['output']);path.unlink()
    _,again=run(**case,transport=transport);assert len(calls)==2
    assert Path(again['files'][next(iter(again['files']))]['draft']['output']).is_file()

def test_provider_permission_failure_blocks_repeated_requests(case):
    calls=[]
    def transport(*_):calls.append(1);raise VisionError('http_403')
    _,state=run(**case,transport=transport)
    assert len(calls)==1 and {r['status'] for r in state['files'].values()}=={'failed','blocked_provider'}

def test_secret_in_response_is_not_persisted(case):
    def transport(*_):
        value,usage=output();value['items'][0]['description']='SYNTHETIC-KEY-ONLY';return value,usage
    journal,state=run(**case,transport=transport)
    assert all(r['status']=='failed' and r['error']=='response_contains_credential' for r in state['files'].values())
    assert 'SYNTHETIC-KEY-ONLY' not in journal.read_text(encoding='utf8')

def test_confirmed_mapping_reuses_ai_without_call_or_overwriting_old_draft(case):
    calls=[]
    def transport(*_):calls.append(1);return output()
    _,state=run(**case,transport=transport)
    old=next(iter(state['files'].values()))['draft']['output']
    _,again=run(**case,transport=transport,mapping_confirmed=True)
    new=next(iter(again['files'].values()))['draft']['output']
    assert len(calls)==2 and old!=new and Path(old).exists()
    book=load_workbook(new);assert book.active['D2'].value==1 and book.active['J2'].value=='EA';book.close()

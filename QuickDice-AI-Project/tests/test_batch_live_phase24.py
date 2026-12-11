import json,gzip
from pathlib import Path
import pymupdf,pytest
from quickdice.batch_manifest import scan
from quickdice.batch_live import run
from quickdice.ocr.schema import BASIC_FIELDS,ITEM_FIELDS
from quickdice.vision.gemini import VisionError

class Catalog:
    def require_model(self,company,profile,model):assert company=='A'
    def profile(self,company,profile):return {'kind':profile}
class Vault:
    def __init__(self):self.reads=0
    def get(self,*_):self.reads+=1;return 'UNIT-SECRET-ONLY'

@pytest.fixture
def example(tmp_path):
    root=tmp_path/'in';root.mkdir();pdf=pymupdf.open()
    for _ in range(2):p=pdf.new_page();p.insert_text((40,60),'SYNTHETIC UNIT')
    pdf.save(root/'test.pdf');pdf.close();return scan(root),tmp_path/'out'

def response(kind):
    cell=dict(value=None,page=None,bbox=None,excerpt=None)
    payload=dict(fields={**{k:dict(cell) for k in BASIC_FIELDS},**{k:dict(cell) for k in ('purchase_order_no','discount_total','balance_due')}},items=[{k:dict(cell) for k in ITEM_FIELDS}])
    text=json.dumps(payload)
    return dict(candidates=[dict(finishReason='STOP',content=dict(parts=[dict(text=text)]))],usageMetadata=dict(totalTokenCount=20)) if kind=='gemini' else dict(choices=[dict(finish_reason='stop',message=dict(content=text))],usage=dict(prompt_tokens=10,completion_tokens=10,total_tokens=20))

def plan():return [dict(provider=k,profile=k,model='unit-model',output_limit=2048,input_limit=100000) for k in ('gemini','deepseek')]

def test_batch_preserves_independent_results_and_does_not_repeat(example):
    manifest,out=example;calls=[];vault=Vault()
    def fake(kind,model,body,secret):calls.append(kind);return response(kind)
    path,state=run(manifest,'A',out,Catalog(),vault,plan(),True,'UNIT',transport=fake)
    assert calls==['gemini','deepseek'] and all(v['status']=='needs_review' and v['pages_completed']==[1,2] for v in state['files'][0]['providers'].values())
    for value in state['files'][0]['providers'].values():
        candidate=json.loads(Path(value['candidate_files'][0]).read_text(encoding='utf-8'))
        assert not candidate['confirmed'] and candidate['simulated'] and not candidate['erp_write']
        with gzip.open(value['calls'][0]['raw_response'],'rt',encoding='utf-8') as stream:assert json.load(stream)
    _,again=run(manifest,'A',out,Catalog(),vault,plan(),True,'UNIT',transport=fake)
    assert calls==['gemini','deepseek'] and path.is_file()

def test_authorization_precedes_key_or_network(example):
    manifest,out=example;vault=Vault();calls=[]
    with pytest.raises(ValueError):run(manifest,'A',out,Catalog(),vault,plan(),False,'UNIT',transport=lambda *args:calls.append(args))
    assert vault.reads==0 and not calls

def test_failure_on_one_provider_does_not_abort_the_other(example):
    manifest,out=example;calls=[]
    def fake(kind,*_):
        calls.append(kind)
        if kind=='gemini':raise VisionError('http_403')
        return response(kind)
    _,state=run(manifest,'A',out,Catalog(),Vault(),plan(),True,'UNIT',transport=fake)
    results=state['files'][0]['providers'];assert calls==['gemini','deepseek']
    assert results['gemini']['status']=='failed' and results['gemini']['error']=='http_403'
    assert results['deepseek']['status']=='needs_review'

def test_changed_source_never_sent(example):
    manifest,out=example;Path(manifest['files'][0]['source']).write_bytes(b'changed');calls=[]
    _,state=run(manifest,'A',out,Catalog(),Vault(),plan(),True,'UNIT',transport=lambda *args:calls.append(args))
    assert not calls and all(x['status']=='failed' for x in state['files'][0]['providers'].values())


def test_pause_resume_preserves_completed_groups(example,monkeypatch):
    manifest,out=example;calls=[]
    def groups(pdf,sha,cancelled):
        for n in (1,2):yield [(n,[dict(text=f'Page {n}'),dict(inlineData=dict(mimeType='image/png',data='aGVsbG8='))])]
    monkeypatch.setattr('quickdice.batch_live.page_groups',groups)
    def fake(kind,model,body,secret):calls.append(kind);return response(kind)
    _,first=run(manifest,'A',out,Catalog(),Vault(),plan(),True,'UNIT',transport=fake,cancelled=lambda:len(calls)==1)
    assert calls==['gemini'] and first['files'][0]['providers']['gemini']['status']=='paused'
    _,second=run(manifest,'A',out,Catalog(),Vault(),plan(),True,'UNIT',transport=fake)
    assert calls==['gemini','gemini','deepseek','deepseek']
    assert all(x['status']=='needs_review' and x['pages_completed']==[1,2] for x in second['files'][0]['providers'].values())

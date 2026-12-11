"""No real keys/network. Real API experiments are a separate authorized runner."""
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
import base64,json
import pytest
from quickdice.vision.deepseek import DeepSeekProvider,from_gemini,unpack
from quickdice.vision.model_catalog import CatalogStore,run_experiment,synthetic_body,declared_model
from quickdice.vision.probe_budget import group,link,hold,status
from quickdice.vision.transfer import validate,restrict
from quickdice.vision.config import VisionConfig
from quickdice.vision.schema import normalize_result
from quickdice.vision.synthetic import fixture,evaluate
from test_vision_phase2a2 import case,raw_result,config,FakeVault,FakeProvider
from test_ocr_review_ui import review_case

class DeepTransport:
    simulated=True
    def __init__(self):self.calls=[]
    def get(self,*_):
        self.calls.append('metadata');return dict(data=[dict(id='deepseek-flash',name='Flash',context_window=1000,max_output_tokens=20000,input_modalities=['text','image'])])
    def generate_for(self,kind,model,body,key):
        self.calls.append(from_gemini(body,model));mode='structured' if body['generationConfig'].get('responseJsonSchema') else 'image' if any('inlineData' in p for p in body['contents'][0]['parts']) else 'text'
        text=json.dumps({'marker':'READY'}) if mode=='structured' else '7' if mode=='image' else 'READY'
        return dict(model=model,choices=[dict(finish_reason='stop',message=dict(content=text))],usage=dict(prompt_tokens=10,completion_tokens=3,total_tokens=13,prompt_cache_hit_tokens=0,prompt_cache_miss_tokens=10))

def test_deepseek_actual_shape_local_simulation(tmp_path):
    store=CatalogStore(tmp_path/'catalog.sqlite3');profile=store.add('A','deepseek','Synthetic DeepSeek')
    transport=DeepTransport();result=run_experiment(store,FakeVault(),'A',profile,'all','deepseek-flash','SYNTHETIC',True,max_requests=4,budget='1',rates=dict(model='deepseek-flash',input='0.30',output='1.20'),transport=transport)
    assert result['simulated'] and result['requests']==4
    assert all(result['steps'][k]['status']=='passed' for k in ('accessible','text','image','structured'))
    assert all(result['steps'][k]['simulated'] for k in ('accessible','text','image','structured'))
    assert transport.calls[2]['messages'][0]['content'][1]['type']=='image_url'
    assert transport.calls[3]['response_format']==dict(type='json_object')
    with pytest.raises(ValueError):store.apply_model('A',profile,'deepseek-flash')

def test_deepseek_no_pdf_substitution():
    body=dict(contents=[dict(parts=[dict(inlineData=dict(mimeType='application/pdf',data='abc'))])])
    with pytest.raises(ValueError,match='PDF'):from_gemini(body,'deepseek-flash')

def test_usage_mapping_does_not_double_count_reasoning():
    text,usage,done=unpack(dict(choices=[dict(finish_reason='stop',message=dict(content='{}'))],usage=dict(prompt_tokens=100,completion_tokens=50,total_tokens=150,completion_tokens_details=dict(reasoning_tokens=20))))
    assert done and usage['candidatesTokenCount']==50 and usage['totalTokenCount']==150

def test_shared_budget_across_platforms_restart_and_failure(tmp_path):
    store=CatalogStore(tmp_path/'catalog.sqlite3');store.profiles('A');gid=group(store,'A','1')
    a=store.experiment('A','gemini','m','image',20,'0');b=store.experiment('A','other','m','image',20,'0');link(store,'A',a,gid);link(store,'A',b,gid)
    hold(store,a,'0.65');store.finish(a,'indeterminate',{'unknown_usage':True},'0.65')
    reopened=CatalogStore(store.path)
    with pytest.raises(ValueError,match='共享批次'):hold(reopened,b,'0.36')
    assert status(reopened,'A',gid)['remaining']=='0.35'
    with pytest.raises(ValueError):link(reopened,'B',b,gid)

def test_scope_grant_binds_crop_and_exact_pages(case):
    document,ledger,c,batch,_,provider,service=case;scope=dict(pages=[1],regions={'1':[.1,.1,.5,.5]},input_type='images')
    grant=ledger.grant('A',document['sha256'],c,[1],'SYNTHETIC',scope=scope)
    with pytest.raises(ValueError,match='区域授权'):service.run(document,'A',batch,grant)
    assert provider.calls==[]
    service.run(document,'A',batch,grant,scope=scope)
    assert provider.calls==['count','generate']

def test_scope_validation_rejects_extra_pages_and_pdf_crops():
    with pytest.raises(ValueError):validate(dict(pages=[2],regions={},input_type='images'),[1])
    with pytest.raises(ValueError):validate(dict(pages=[1],regions={'1':[0,0,1,1]},input_type='pdf'),[1])
    with pytest.raises(ValueError):validate(dict(pages=[1,1]),[1])

def test_evidence_outside_scope_is_not_accepted():
    raw=raw_result();result=normalize_result(raw,'A','sha',1,'deepseek','deepseek-flash');original=deepcopy(result['fields']['invoice_total'])
    restrict(result,dict(pages=[1],regions={'1':[.5,.5,.9,.9]},input_type='images'))
    field=result['fields']['invoice_total'];assert field['value']==original['value'] and field['bbox']==original['bbox'] and field['evidence']==[] and field['status']=='source_missing' and not field['confirmed']

def test_dynamic_model_configuration_never_enables_cloud_by_itself():
    c=VisionConfig(model='gemini-future-flash');assert c.validate() and not c.cloud_enabled
    with pytest.raises(ValueError):c.validate(for_call=True)
    ds=replace(config(),provider='deepseek',profile='profile_unit',model='deepseek-flash',pricing_model='deepseek-flash',pricing_source='https://api-docs.deepseek.com/quick_start/pricing/')
    assert ds.validate(for_call=True)
    with pytest.raises(ValueError):replace(ds,pricing_source='https://api-docs.deepseek.com.evil.test/').validate(for_call=True)

def test_synthetic_fixture_and_no_code_inference():
    data=fixture();assert data['synthetic'] and len(data['images'])==2 and data['pdf'].startswith(b'%PDF')
    assert data['expected']['items'][0]['item_code']=='SYN-A01' and all(r['item_code'] is None for r in data['expected']['items'][1:])
    from quickdice.ocr.schema import BASIC_FIELDS,ITEM_FIELDS
    cell=lambda v:dict(value=v,page=1,bbox=[0,0,.5,.5],excerpt=v)
    payload=dict(fields={k:cell(data['expected']['fields'].get(k)) for k in BASIC_FIELDS},items=[{k:cell(row.get(k)) for k in ITEM_FIELDS} for row in data['expected']['items']])
    assert evaluate(payload)['passed'];payload['items'][1]['item_code']['value']='MODEL-55'
    assert not evaluate(payload)['passed']

def test_cloud_candidates_do_not_replace_local_or_reset_review(review_case):
    _,_,r,_,_=review_case;before=deepcopy(r.document);scope=r.item_import.scope
    result=normalize_result(raw_result(),'1',r.document['sha256'],1,'gemini','gemini-unit');r.vision_panel.data=result;r.refresh_projection()
    assert r.document==before and r.item_import.scope==scope
    assert r.presented['fields']['supplier_invoice_no']['value']=='UNIT-123'
    other=deepcopy(result);other['provider']='deepseek';other['model']='deepseek-unit';other['fields']['invoice_total']['value']='999.99'
    r.differences.load(r.document,result,{});r.differences.load(r.document,other,{})
    assert set(r.differences.providers)=={'gemini','deepseek'} and r.differences.table.columnCount()==6
    assert r.document==before and r.differences.providers['gemini']['fields']['invoice_total']['value']=='116.00'

def test_deepseek_transport_host_header_redaction_and_no_redirect(monkeypatch):
    captured={}
    class Response:
        status=200
        def read(self,*_):return b'{"choices":[{"finish_reason":"stop","message":{"content":"{}"}}],"usage":{}}'
    class Connection:
        def __init__(self,host,**_):captured['host']=host
        def request(self,method,path,body,headers):captured.update(path=path,body=body,headers=headers)
        def getresponse(self):return Response()
        def close(self):pass
    monkeypatch.setattr('quickdice.vision.deepseek.http.client.HTTPSConnection',Connection)
    DeepSeekProvider().post('deepseek-flash',{'messages':[]},'SYNTHETIC-ONLY-KEY')
    assert captured['host']=='api.deepseek.com' and captured['path']=='/chat/completions'
    assert captured['headers']['Authorization']=='Bearer SYNTHETIC-ONLY-KEY' and b'SYNTHETIC-ONLY-KEY' not in captured['body']
    Response.status=302
    with pytest.raises(Exception,match='http_302'):DeepSeekProvider().post('deepseek-flash',{},'SYNTHETIC-ONLY-KEY')


def test_failed_probe_keeps_authorization_and_unknown_cost_reservation(tmp_path):
    from quickdice.vision.gemini import VisionError
    class Denied(DeepTransport):
        def generate_for(self,*_):raise VisionError('http_403')
    store=CatalogStore(tmp_path/'catalog.sqlite3');profile=store.add('A','deepseek','UNIT')
    with pytest.raises(VisionError):run_experiment(store,FakeVault(),'A',profile,'image','deepseek-flash','UNIT synthetic authorization',True,max_requests=2,budget='1',rates=dict(model='deepseek-flash',input='0.30',output='1.20'),transport=Denied())
    record=store.records('A')[0];detail=json.loads(record['details'])
    assert detail['approved'] and detail['simulated'] and detail['budget_group']
    assert detail['estimated_usd'] is None and Decimal(detail['uncertain_reservation_usd'])>0
    assert Decimal(record['held'])>0 and detail['error']=='http_403'


def test_render_selected_crop_does_not_include_other_page_or_ocr(tmp_path):
    import hashlib,pymupdf
    from quickdice.vision.service import render_parts,manifest
    pdf=tmp_path/'SYNTHETIC.pdf';doc=pymupdf.open()
    for text in ('SELECTED SYNTHETIC PAGE','UNAUTHORIZED SYNTHETIC PAGE'):
        page=doc.new_page(width=500,height=500);page.insert_text((50,50),text)
    doc.save(pdf);doc.close()
    token=lambda text,box:dict(text=text,box=box)
    data=dict(source_pdf=str(pdf),sha256=hashlib.sha256(pdf.read_bytes()).hexdigest(),company_id='A',pages=[dict(number=1,tokens=[token('INSIDE',[.15,.15,.2,.2]),token('OUTSIDE',[.7,.7,.8,.8])]),dict(number=2,tokens=[token('OTHERPAGE',[.15,.15,.2,.2])])])
    info=manifest(data,'A');scope=dict(pages=[1],regions={'1':[.1,.1,.4,.4]},input_type='images')
    parts=render_parts(info,data,replace(config(),include_ocr=True),lambda:False,scope)
    assert len([p for p in parts if 'inlineData' in p])==1
    auxiliary=parts[-1]['text'];assert 'INSIDE' in auxiliary and 'OUTSIDE' not in auxiliary and 'OTHERPAGE' not in auxiliary
    native=render_parts(info,data,config(),lambda:False,dict(pages=[1],regions={},input_type='pdf'))
    with pymupdf.open(stream=base64.b64decode(native[1]['inlineData']['data']),filetype='pdf') as subset:
        assert len(subset)==1 and 'SELECTED' in subset[0].get_text() and 'UNAUTHORIZED' not in subset[0].get_text()


def test_deepseek_service_uses_one_generate_and_retains_raw_result(case):
    from quickdice.vision.service import VisionService
    document,ledger,c,_,_,_,_=case
    c=replace(c,provider='deepseek',profile='unit-profile',model='deepseek-flash',pricing_model='deepseek-flash',pricing_source='https://api-docs.deepseek.com/quick_start/pricing/')
    ledger.save('A',c);batch=ledger.batch('A',c);grant=ledger.grant('A',document['sha256'],c,[1],'UNIT')
    class Provider:
        simulated=True;metadata={'context_window':1000};calls=0
        def generate(self,model,body,key):
            self.calls+=1;assert body['messages'][0]['content'][1]['type']=='text' or any(p['type']=='image_url' for p in body['messages'][0]['content'])
            return raw_result(),dict(promptTokenCount=10,candidatesTokenCount=20,totalTokenCount=30,_raw_text='UNIT RAW RESPONSE',_raw_response={'UNIT':'response'})
    provider=Provider();service=VisionService(ledger,FakeVault(),ledger.path.parent/'ds-output',provider=provider)
    output,cached=service.run(document,'A',batch,grant);result=json.loads(output.read_text(encoding='utf-8'))
    assert not cached and provider.calls==1 and [r['kind'] for r in ledger.calls('A')]==['generate']
    assert result['raw_text']=='UNIT RAW RESPONSE' and result['raw_response']=={'UNIT':'response'}
    assert not result['confirmed'] and result['provider']=='deepseek'

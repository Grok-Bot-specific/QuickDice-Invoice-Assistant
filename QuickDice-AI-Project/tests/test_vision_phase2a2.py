"""Synthetic transport fixtures only. These tests never contact Google or send samples."""
from copy import deepcopy
from dataclasses import asdict
from decimal import Decimal
import hashlib,json,os,uuid
from pathlib import Path
import pymupdf as fitz
import pytest
from quickdice.vision.config import VisionConfig
from quickdice.vision.credentials import WindowsVault
from quickdice.vision.ledger import VisionLedger
from quickdice.vision.service import VisionService,manifest,route_advice
from quickdice.vision.schema import normalize_result,output_schema
from quickdice.vision.evaluation import compare,evaluate
from quickdice.vision.annotation import confirm_row
from quickdice.ocr.schema import BASIC_FIELDS,ITEM_FIELDS,Invoice,Value,PageResult,Token
from quickdice.ocr.ground_truth import candidate_workspace,ITEM_LABELS
from quickdice.ocr.provenance import confirmation_valid


class FakeVault:
    def __init__(self,secret='SYNTHETIC_SECRET_DO_NOT_TRANSMIT'):self.secret=secret
    def get(self,*_):return self.secret


def raw_result():
    def cell(v=None):return dict(value=v,page=1,bbox=[.1,.2,.8,.25],excerpt=str(v) if v is not None else None)
    fields={key:cell() for key in BASIC_FIELDS};fields['invoice_total']=cell('116.00')
    return dict(fields=fields,items=[{key:cell('Synthetic typo kept' if key=='description' else None) for key in ITEM_FIELDS}])


class FakeProvider:
    simulated=True
    def __init__(self):self.calls=[]
    def count(self,*args):self.calls.append('count');return 100
    def generate(self,*args):self.calls.append('generate');return raw_result(),dict(promptTokenCount=100,candidatesTokenCount=50,thoughtsTokenCount=0)


def config():
    return VisionConfig(cloud_enabled=True,allow_pages=True,data_terms_ack=True,billing_terms='paid',
        input_usd_per_million='0.30',output_usd_per_million='2.50',pricing_model='gemini-2.5-flash',pricing_checked_on='2026-10-26',
        pricing_source='https://ai.google.dev/gemini-api/docs/pricing')


@pytest.fixture
def case(tmp_path):
    pdf=tmp_path/'SYNTHETIC.pdf';doc=fitz.open();doc.new_page().insert_text((50,50),'SYNTHETIC UNIT DOCUMENT - NOT A REAL INVOICE');doc.save(pdf);doc.close()
    data=dict(source_pdf=str(pdf),sha256=hashlib.sha256(pdf.read_bytes()).hexdigest(),company_id='A',pages=[dict(number=1,tokens=[],embedded=[],kind='Scanned PDF',elapsed=1)],
        fields={key:dict(value=None,evidence=[]) for key in BASIC_FIELDS},items=[],checks=[],issues=[],simulated=False)
    ledger=VisionLedger(tmp_path/'vision.sqlite3');c=config();ledger.save('A',c)
    batch=ledger.batch('A',c);grant=ledger.grant('A',data['sha256'],c,[1],'SYNTHETIC TEST ACTOR')
    provider=FakeProvider();service=VisionService(ledger,FakeVault(),tmp_path/'results',provider)
    return data,ledger,c,batch,grant,provider,service


@pytest.mark.parametrize('override',[{'cloud_enabled':False},{'allow_pages':False},{'data_terms_ack':False},{'billing_terms':'unknown'},{'billing_terms':'unpaid'}])
def test_default_or_incomplete_cloud_consent_never_reaches_transport(case,override):
    data,ledger,c,batch,grant,provider,service=case
    for k,v in override.items():setattr(c,k,v)
    ledger.save('A',c)
    with pytest.raises(ValueError):service.run(data,'A',batch,grant)
    assert provider.calls==[] and ledger.calls('A')==[]


def test_missing_key_makes_no_network_calls(case):
    data,ledger,_,batch,grant,provider,service=case;service.vault=FakeVault(None)
    with pytest.raises(ValueError,match='API Key'):service.run(data,'A',batch,grant)
    assert provider.calls==[]


def test_wrong_company_document_or_grant_cannot_upload(case):
    data,ledger,_,batch,grant,provider,service=case
    with pytest.raises(ValueError):service.run(data,'B',batch,grant)
    with pytest.raises(ValueError):service.run(data,'A',batch,'wrong grant')
    changed=deepcopy(data);changed['sha256']='other'
    with pytest.raises(ValueError):service.run(changed,'A',batch,grant)
    assert provider.calls==[]


def test_mock_roundtrip_is_marked_simulated_and_cache_avoids_repeated_calls(case):
    data,ledger,_,batch,grant,provider,service=case;before=deepcopy(data)
    path,cached=service.run(data,'A',batch,grant);result=json.loads(path.read_text('utf-8'))
    assert not cached and result['simulated'] and result['fields']['invoice_total']['value']=='116.00'
    assert result['fields']['invoice_total']['confirmed'] is False and data==before
    assert result['estimated_cost_usd']=='0.000155'
    assert service.run(data,'A',batch,grant)==(path,True)
    assert provider.calls==['count','generate'] and len(ledger.calls('A'))==2
    assert 'SYNTHETIC_SECRET_DO_NOT_TRANSMIT' not in path.read_text('utf-8')
    with pytest.raises(ValueError,match='模拟'):compare(data,result,candidate_workspace(dict(data,items=[])))


def test_budget_blocks_generation_after_preflight(case):
    data,ledger,c,_,_,provider,service=case;c.batch_budget_usd='0.000001';ledger.save('A',c)
    batch=ledger.batch('A',c);grant=ledger.grant('A',data['sha256'],c,[1],'UNIT')
    with pytest.raises(ValueError,match='预算'):service.run(data,'A',batch,grant)
    assert provider.calls==['count'] and len(ledger.calls('A'))==1


def test_failed_generation_retains_reservation_and_stops_retry(case):
    data,ledger,_,batch,grant,provider,service=case
    def fail(*_):provider.calls.append('generate');raise RuntimeError('synthetic failure')
    provider.generate=fail
    with pytest.raises(RuntimeError):service.run(data,'A',batch,grant)
    call=ledger.calls('A')[-1]
    assert call['state']=='indeterminate' and Decimal(call['held_usd'])>0 and call['cost_estimate_usd'] is None
    with pytest.raises(ValueError,match='上限'):service.run(data,'A',batch,grant)
    assert provider.calls==['count','generate']


def test_unknown_usage_is_not_reported_as_free(case):
    data,ledger,_,batch,grant,provider,service=case;provider.generate=lambda *_:(raw_result(),{})
    path,_=service.run(data,'A',batch,grant);result=json.loads(path.read_text('utf-8'))
    assert result['estimated_cost_usd'] is None and ledger.calls('A')[-1]['state']=='usage_unknown'
    assert Decimal(ledger.calls('A')[-1]['held_usd'])>0


def test_cancellation_before_transport(case):
    data,ledger,_,batch,grant,provider,service=case;service.cancelled=lambda:True
    with pytest.raises(InterruptedError):service.run(data,'A',batch,grant)
    assert provider.calls==[]


def test_revocation_during_render_stops_all_transmission(case,monkeypatch):
    data,ledger,c,batch,grant,provider,service=case
    def revoke(*_):ledger.save('A',c);return []
    monkeypatch.setattr('quickdice.vision.service.render_parts',revoke)
    with pytest.raises(ValueError,match='授权'):service.run(data,'A',batch,grant)
    assert provider.calls==[] and ledger.calls('A')==[]


def test_thinking_tokens_are_included_in_cost_estimate(case):
    data,ledger,_,batch,grant,provider,service=case
    provider.generate=lambda *_:(raw_result(),dict(promptTokenCount=100,candidatesTokenCount=50,thoughtsTokenCount=100))
    path,_=service.run(data,'A',batch,grant)
    assert json.loads(path.read_text('utf-8'))['estimated_cost_usd']=='0.000405'


def test_secret_echo_in_usage_is_not_persisted(case):
    data,ledger,_,batch,grant,provider,service=case
    provider.generate=lambda *_:(raw_result(),{'echo':'SYNTHETIC_SECRET_DO_NOT_TRANSMIT'})
    with pytest.raises(ValueError):service.run(data,'A',batch,grant)
    assert 'SYNTHETIC_SECRET_DO_NOT_TRANSMIT'.encode() not in ledger.path.read_bytes()
    assert not list(service.output.rglob('*.json'))


def test_model_missing_location_stays_unverified():
    raw=raw_result();raw['fields']['invoice_total'].update(page=None,bbox=None)
    result=normalize_result(raw,'A','sha',1,'gemini','UNIT')
    cell=result['fields']['invoice_total']
    assert cell['value']=='116.00' and cell['status']=='source_missing' and not cell['evidence'] and not cell['confirmed']


def test_model_cannot_supply_confirmation_or_extra_fields():
    raw=raw_result();raw['fields']['invoice_total']['confirmed']=True
    with pytest.raises(ValueError):normalize_result(raw,'A','sha',1,'gemini','UNIT')
    assert set(output_schema()['properties']['fields']['properties'])==set(BASIC_FIELDS)


def test_unverified_model_or_wrong_price_quote_cannot_send():
    c=config();c.model='gemini-unverified-future'
    with pytest.raises(ValueError,match='价格'):c.validate(for_call=True)
    c=config();c.pricing_model='gemini-other'
    with pytest.raises(ValueError,match='价格'):c.validate(for_call=True)


def test_gemini_transport_uses_header_and_fixed_host_without_redirects(monkeypatch):
    from quickdice.vision.gemini import GeminiProvider,VisionError,body_for
    captured={}
    class Response:
        status=200
        def read(self,*_):return b'{"totalTokens":10}'
    class Connection:
        def __init__(self,host,**kwargs):captured['host']=host
        def request(self,method,path,body,headers):captured.update(path=path,body=body,headers=headers)
        def getresponse(self):return Response()
        def close(self):pass
    monkeypatch.setattr('quickdice.vision.gemini.http.client.HTTPSConnection',Connection)
    provider=GeminiProvider();body=body_for([],config())
    assert provider.count('gemini-2.5-flash',body,'SYNTHETIC-SECRET')==10
    assert captured['host']=='generativelanguage.googleapis.com'
    assert captured['headers']['x-goog-api-key']=='SYNTHETIC-SECRET'
    assert 'SYNTHETIC-SECRET' not in captured['path'] and b'SYNTHETIC-SECRET' not in captured['body']
    Response.status=302
    with pytest.raises(VisionError,match='http_302'):provider.count('gemini-2.5-flash',body,'SYNTHETIC-SECRET')
    with pytest.raises(VisionError,match='invalid_endpoint'):provider.count('other/evil',body,'SYNTHETIC-SECRET')


def test_settings_have_no_secret_slots_and_configuration_change_revokes_grants(case):
    data,ledger,c,_,grant,_,_=case
    with pytest.raises(ValueError):VisionConfig.load({'api_key':'secret'})
    ledger.save('A',c)
    with pytest.raises(ValueError):ledger.authorized(grant,'A',data['sha256'],c,[1])
    assert ledger.settings('B').cloud_enabled is False
    assert 'SYNTHETIC_SECRET_DO_NOT_TRANSMIT'.encode() not in ledger.path.read_bytes()


def test_failed_call_retains_model_price_and_source_snapshot(case):
    data,ledger,c,batch,grant,provider,service=case
    def fail(*_):raise RuntimeError('SYNTHETIC failure')
    provider.count=fail
    with pytest.raises(RuntimeError):service.run(data,'A',batch,grant)
    c.model='gemini-2.5-flash-lite';ledger.save('A',c)
    row=ledger.calls('A')[0];snapshot=json.loads(row['config_json'])
    assert snapshot['model']=='gemini-2.5-flash' and snapshot['input_usd_per_million']=='0.30'
    assert row['source']==data['source_pdf'] and row['sha']==data['sha256']


def test_windows_credential_manager_roundtrip_isolated_test_key(tmp_path):
    if os.name!='nt':pytest.skip('Windows vault integration')
    vault=WindowsVault(tmp_path);company='UNIT-'+uuid.uuid4().hex;secret='SYNTHETIC-KEY-'+uuid.uuid4().hex
    assert vault.get(company,'gemini') is None
    try:
        vault.put(company,'gemini',secret)
        assert vault.get(company,'gemini')==secret and vault.get(company+'OTHER','gemini') is None
    finally:vault.delete(company,'gemini')
    assert vault.get(company,'gemini') is None and not list(tmp_path.iterdir())


def annotation_document():
    doc=Invoice('SYNTHETIC.pdf','unit-sha','A',[PageResult(1,'Scanned PDF',100,100,'')],simulated=True)
    doc.fields={key:Value() for key in BASIC_FIELDS}
    doc.items=[{key:Value('Typo must stay' if key=='description' else None,evidence=[Token('Synthetic',[.1,.2,.8,.25],.9,'UNIT',1)]) for key in ITEM_FIELDS}]
    return doc.to_dict()


def test_explicit_row_confirmation_preserves_ocr_and_needs_actor():
    document=annotation_document();truth=candidate_workspace(document);before=deepcopy(truth)
    with pytest.raises(ValueError):confirm_row(truth,0,document,'',{},'')
    result=confirm_row(truth,0,document,'UNIT REVIEWER',{},'')
    assert truth==before
    assert all(confirmation_valid(result['items'][0][k],document) for k in (*ITEM_LABELS,'__row__'))
    assert result['items'][0]['quantity']['confirmed_absent'] is True
    assert result['items'][0]['description']['original_value']=='Synthetic'


def test_row_edit_requires_reason_and_records_before_after():
    document=annotation_document();truth=candidate_workspace(document)
    with pytest.raises(ValueError):confirm_row(truth,0,document,'UNIT',{'description':'Manual'},'')
    result=confirm_row(truth,0,document,'UNIT',{'description':'Manual'},'对照原图')
    cell=result['items'][0]['description']
    assert cell['value']=='Manual' and cell['structured_candidate_value']=='Typo must stay'
    assert cell['edit_history'][-1]['reason']=='对照原图' and cell['edit_history'][-1]['before']=='Typo must stay'


def test_matching_models_never_create_ground_truth_confirmation():
    document=annotation_document();truth=candidate_workspace(document);before=deepcopy(truth)
    result=evaluate(document,document,truth)
    assert all(not v['assessed'] for v in result['fields'].values()) and result['line_recall'] is None
    assert result['full_invoice_extraction_usable'] is None and truth==before
    assert not route_advice(document)['automatic_cloud_call']


def test_date_metric_accepts_exact_human_verified_literal_without_guessing():
    document=annotation_document();truth=candidate_workspace(document)
    cell=truth['fields']['invoice_date']
    cell.update(value='2026-10-03',original_value='03/10/2026',confirmed=True,reviewer='SYNTHETIC reviewer',confirmed_at='2026-10-26',
        page=1,bbox=[.1,.1,.2,.2],source_sha256=document['sha256'],page_confirmed=True,confirmation_source='human_annotation_ui')
    predicted=deepcopy(document);predicted['fields']['invoice_date']['value']='03/10/2026'
    assert evaluate(document,predicted,truth)['fields']['invoice_date']['correct']
    predicted['fields']['invoice_date']['value']='2026-03-10'
    assert not evaluate(document,predicted,truth)['fields']['invoice_date']['correct']
    assert cell['value']=='2026-10-03' and document['fields']['invoice_date']['value'] is None

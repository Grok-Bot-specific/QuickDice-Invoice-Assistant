"""All model responses here are explicitly mocked; no live keys/network/invoices."""
from copy import deepcopy
import json
import pytest
from quickdice.vision.model_catalog import CatalogStore,run_experiment,declared_model
from quickdice.vision.gemini import VisionError
from quickdice.ui.presentation import project
from quickdice.ocr.schema import Token,Value
from dataclasses import asdict


class Vault:
    def get(self,*_):return 'SYNTHETIC_KEY'


class Transport:
    simulated=True
    def __init__(self):self.calls=[]
    def get(self,kind,resource,key,token=None):
        self.calls.append(('get',kind,resource))
        meta={'name':'models/gemini-test','displayName':'Synthetic model','supportedGenerationMethods':['generateContent'],'inputTokenLimit':1000}
        return {'models':[meta]} if resource=='list' else meta
    def generate(self,model,body,key):
        self.calls.append(('generate',model,body))
        value='7' if any('inlineData' in p for p in body['contents'][0]['parts']) else json.dumps({'marker':'READY'}) if 'responseJsonSchema' in body['generationConfig'] else 'READY'
        return {'candidates':[{'finishReason':'STOP','content':{'parts':[{'text':value}]}}],'usageMetadata':{'promptTokenCount':10,'totalTokenCount':12}}


@pytest.fixture
def catalog(tmp_path):
    store=CatalogStore(tmp_path/'models.sqlite3');store.profiles('A');return store


def run(store,transport,mode='all',**kwargs):
    return run_experiment(store,Vault(),'A','gemini',mode,'' if mode=='discover' else 'gemini-test','SYNTHETIC ACTOR',True,
        rates={'model':'gemini-test','input':'1','output':'1'},transport=transport,**kwargs)


def test_no_authorization_produces_no_network_or_test_records(catalog):
    transport=Transport()
    with pytest.raises(ValueError):run_experiment(catalog,Vault(),'A','gemini','all','gemini-test','SYNTHETIC',False,transport=transport)
    assert not transport.calls and not catalog.records('A')


def test_discovery_never_infers_vision_or_structured_capability(catalog):
    transport=Transport();result=run(catalog,transport,'discover')
    model=catalog.models('A','gemini')[0]
    assert json.loads(model['inputs']) is None and json.loads(model['tests'])=={}
    assert result['simulated'] and result['steps']['credentials']['status']=='passed'
    assert len(transport.calls)==1 and not result['financial_invoice_uploaded']


def test_failed_discovery_does_not_fabricate_models(catalog):
    transport=Transport()
    def fail(*_):raise VisionError('http_403')
    transport.get=fail
    with pytest.raises(VisionError):run(catalog,transport,'discover')
    assert not catalog.models('A','gemini')
    assert '403' in catalog.profile('A','gemini')['status']


def test_independent_model_tests_record_each_stage_and_synthetic_scope(catalog):
    transport=Transport();result=run(catalog,transport)
    assert result['requests']==4 and result['scope']=='synthetic_only' and result['simulated']
    states=json.loads(catalog.models('A','gemini')[0]['tests'])
    assert set(states)=={'accessible','text','image','structured'}
    assert all(s['status']=='passed' and s['simulated'] for s in states.values())
    assert all('SYNTHETIC_KEY' not in json.dumps(call) for call in transport.calls)
    assert b'SYNTHETIC_KEY' not in catalog.path.read_bytes()


def test_limits_stop_before_following_generation_and_keep_history(catalog):
    transport=Transport()
    with pytest.raises(ValueError):run(catalog,transport,max_requests=1)
    assert len(transport.calls)==1
    record=catalog.records('A')[0]
    assert record['state']=='interrupted_or_failed' and record['held']=='0'


def test_budget_prevents_paid_test(catalog):
    transport=Transport()
    with pytest.raises(ValueError):run(catalog,transport,budget='0.000001')
    assert len(transport.calls)==1


def test_connection_and_key_changes_do_not_mix_companies(catalog):
    transport=Transport();run(catalog,transport)
    before=catalog.records('A');catalog.profiles('B')
    assert not catalog.models('B','gemini') and not catalog.records('B')
    catalog.invalidate('A','gemini')
    assert json.loads(catalog.models('A','gemini')[0]['tests'])=={}
    assert len(catalog.records('A'))==len(before)+1
    assert 'previous' in json.loads(catalog.records('A')[0]['details'])


def test_unknown_platform_is_manual_not_a_fake_adapter(catalog):
    ident=catalog.add('A','manual','Future provider')
    catalog.upsert('A',ident,'manual-model','Manual',None,{'origin':'manual_unverified'})
    transport=Transport()
    with pytest.raises(ValueError):run_experiment(catalog,Vault(),'A',ident,'access','manual-model','UNIT',True,transport=transport)
    assert not transport.calls
    with pytest.raises(ValueError):catalog.profile('B',ident)


def test_declared_input_is_only_taken_from_explicit_metadata():
    assert declared_model({'id':'unit','input_modalities':['text']},'deepseek')[2]==['text']
    assert declared_model({'name':'models/unit','supportedGenerationMethods':['generateContent']},'gemini')[2] is None


def cell(value,box=[.1,.2,.8,.25]):
    return {'value':value,'evidence':[asdict(Token(value or '',box,.9,'SYNTHETIC',1))],'source':'structured','status':'needs_review'}


def document():
    return {'company_id':'A','sha256':'unit','fields':{'invoice_total':cell('101'),'supplier_name':cell(None)},
        'items':[{'description':cell('Original typo'),'quantity':cell('2')}]}


def test_unified_view_retains_conflict_without_touching_sources():
    local=document();visual=document();visual['fields']['invoice_total']=cell('102');visual['fields']['supplier_name']=cell('AI name')
    before=deepcopy((local,visual));result=project(local,visual)
    assert (local,visual)==before
    assert result['fields']['invoice_total']['value']=='101' and result['fields']['invoice_total']['presentation_conflict']
    assert result['fields']['supplier_name']['value']=='AI name' and local['fields']['supplier_name']['value'] is None
    assert result['fields']['invoice_total']['source_candidates']['vision_ai']['value']=='102'


def test_ambiguous_item_rows_are_not_joined_by_index():
    local=document();visual=document();visual['items'][0]['description']=cell('Different row',[.1,.5,.8,.55]);visual['items'][0]['quantity']=cell('3',[.1,.5,.8,.55])
    result=project(local,visual)
    assert len(result['items'])==2 and result['items'][1]['unmatched']
    assert result['items'][0]['values']['quantity']['value']=='2'
    with pytest.raises(ValueError):project(local,dict(visual,company_id='OTHER'))


def test_display_does_not_treat_money_format_as_a_new_financial_value():
    local=document();local['fields']['invoice_total'].update(value='101.00',candidates=['101.00','101'],status='candidate_conflict')
    original=deepcopy(local);result=project(local)
    assert not result['fields']['invoice_total']['presentation_conflict']
    assert local==original and result['fields']['invoice_total']['value']=='101.00'

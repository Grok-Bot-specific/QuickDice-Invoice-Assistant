"""All network transports are explicit simulations. No financial or credential access."""
from copy import deepcopy
from pathlib import Path
import json,hashlib
import pytest
from quickdice.vision.model_catalog import CatalogStore,run_experiment
from quickdice.vision.quick_probe import MAX_REQUESTS,MAX_OUTPUT,bounded_body,validate_body
from quickdice.vision.gemini import VisionError
from quickdice.code_resolution import resolve,code_signature,digest
from quickdice.code_quality import fixture_assessment
from quickdice.ui.probe_status import rows,summary
from test_ocr_review_ui import review_case
from test_patch_a4 import export_case

class Vault:
    def __init__(self,value='SYNTHETIC-ONLY-UNIT-KEY'):self.value=value;self.reads=0
    def get(self,*_):self.reads+=1;return self.value

class Transport:
    simulated=True
    def __init__(self,fail=None,bad_json=False):self.calls=[];self.fail=fail or {};self.bad_json=bad_json
    def get(self,kind,model,key):
        self.calls.append('access')
        if 'access' in self.fail:raise VisionError(self.fail['access'])
        meta=dict(name='models/'+model,id=model,displayName='Synthetic model',inputTokenLimit=1000,outputTokenLimit=10000,context_window=1000,max_output_tokens=10000)
        return dict(data=[meta]) if kind=='deepseek' else meta
    def generate_for(self,kind,model,body,key):
        mode='structured' if body['generationConfig'].get('responseJsonSchema') else 'image' if any('inlineData' in p for p in body['contents'][0]['parts']) else 'text'
        self.calls.append((mode,deepcopy(body)));validate_body(body)
        if mode in self.fail:raise VisionError(self.fail[mode])
        text='READY' if mode=='text' else '7' if mode=='image' else 'not json' if self.bad_json else json.dumps(dict(invoice_no='SYNTHETIC-001',invoice_total='12.34'))
        if kind=='deepseek':return dict(choices=[dict(finish_reason='stop',message=dict(content=text))],usage=dict(prompt_tokens=10,completion_tokens=3,total_tokens=13))
        return dict(candidates=[dict(finishReason='STOP',content=dict(parts=[dict(text=text)]))],usageMetadata=dict(promptTokenCount=10,totalTokenCount=13))

@pytest.fixture
def catalog(tmp_path):
    store=CatalogStore(tmp_path/'catalog.sqlite3');store.profiles('A');store.upsert('A','gemini','unpriced-flash','Synthetic model',None,{})
    return store

def quick(store,transport=None,vault=None,**kwargs):return run_experiment(store,vault or Vault(),'A','gemini','quick','unpriced-flash','UNIT explicit synthetic authorization',True,transport=transport or Transport(),**kwargs)

def test_quick_unknown_price_is_not_zero_and_has_fixed_limits(catalog):
    transport=Transport();result=quick(catalog,transport,budget='not-a-dollar-budget',rates=None,output_limit=32768,max_requests=6)
    assert result['requests']==MAX_REQUESTS==4 and len(transport.calls)==4
    assert result['estimated_usd'] is None and result['cost_status']=='unknown_no_dollar_guarantee'
    assert result['max_output_tokens']==512 and result['max_total_output_tokens']==1536
    assert all(body['generationConfig']['maxOutputTokens']==512 for _,body in transport.calls[1:])
    assert result['all_passed'] and result['steps']['invoice']['same_request']=='structured'
    assert 'pdf' not in result['steps'] and catalog.default('A') is None
    assert 'SYNTHETIC-ONLY-UNIT-KEY' not in json.dumps(catalog.records('A'))
    with pytest.raises(ValueError):catalog.apply_model('A','gemini','unpriced-flash')

def test_quick_without_authorization_never_reads_vault(catalog):
    vault=Vault();transport=Transport()
    with pytest.raises(ValueError):run_experiment(catalog,vault,'A','gemini','quick','unpriced-flash','UNIT',False,transport=transport)
    assert vault.reads==0 and transport.calls==[]

def test_missing_key_is_recorded_without_request(catalog):
    transport=Transport()
    with pytest.raises(ValueError,match='missing_key'):quick(catalog,transport,Vault(None))
    record=json.loads(catalog.records('A')[0]['details'])
    assert record['requests']==0 and record['error']=='missing_key' and record['estimated_usd'] is None

@pytest.mark.parametrize('error',['http_401','http_403','http_404'])
def test_inaccessible_model_never_inherits_past_success(catalog,error):
    catalog.save_tests('A','gemini','unpriced-flash',{k:dict(status='passed',simulated=False) for k in ('accessible','text','image','structured','invoice')})
    transport=Transport({'access':error})
    with pytest.raises(ValueError):quick(catalog,transport)
    states=json.loads(catalog.models('A','gemini')[0]['tests'])
    assert states['accessible']['status']=='failed' and states['text']['status']=='not_tested'
    assert len(transport.calls)==1 and catalog.default('A') is None

def test_image_failure_keeps_text_and_json_results_separate(catalog):
    result=quick(catalog,Transport({'image':'http_400'}))
    assert not result['all_passed'] and result['steps']['text']['status']=='passed'
    assert result['steps']['image']['status']=='failed' and result['steps']['structured']['status']=='passed'
    assert '成功' not in dict(rows(result['steps'],'gemini'))['图片理解']

def test_invalid_json_is_not_success_or_invoice_proof(catalog):
    result=quick(catalog,Transport(bad_json=True))
    assert result['steps']['structured']['status']=='failed' and result['steps']['invoice']['status']=='failed'
    assert catalog.default('A') is None

def test_cancellation_does_not_repeat_requests(catalog):
    transport=Transport()
    with pytest.raises(ValueError,match='cancelled'):quick(catalog,transport,cancelled=lambda:len(transport.calls)>0)
    assert len(transport.calls)==1
    assert json.loads(catalog.records('A')[0]['details'])['estimated_usd'] is None

def test_strict_complete_test_cannot_use_quick_to_skip_budget(catalog):
    for rates,budget in [(None,'1'),(dict(model='unpriced-flash',input='.3',output='1.2'),'.0000001')]:
        transport=Transport()
        with pytest.raises(ValueError):run_experiment(catalog,Vault(),'A','gemini','multimodal_suite','unpriced-flash','UNIT',True,transport=transport,rates=rates,budget=budget)
        assert transport.calls==['access']

def test_default_still_requires_all_real_proofs_and_explicit_application(catalog):
    catalog.verified('A','gemini',False);catalog.apply_platform('A','gemini')
    all_tests={k:dict(status='passed',simulated=False) for k in ('accessible','text','image','structured','invoice')}
    catalog.save_tests('A','gemini','unpriced-flash',dict(all_tests,invoice=dict(status='not_tested')))
    with pytest.raises(ValueError):catalog.apply_model('A','gemini','unpriced-flash')
    catalog.save_tests('A','gemini','unpriced-flash',all_tests);assert catalog.default('A') is None
    catalog.apply_model('A','gemini','unpriced-flash');assert catalog.default('A')['model']=='unpriced-flash'
    catalog.upsert('A','gemini','another-model','Other',None,{})
    with pytest.raises(ValueError):catalog.apply_model('A','gemini','another-model')
    assert not catalog.models('B','gemini')
    catalog.invalidate('A','gemini');assert catalog.default('A') is None

def test_pdf_never_inferred_from_image_or_json(catalog):
    result=quick(catalog);assert dict(rows(result['steps'],'gemini'))['原生 PDF']=='未测试'
    assert dict(rows(result['steps'],'deepseek'))['原生 PDF']=='不支持（当前适配器）'
    assert '模拟' in summary(result['steps'])

def test_input_guard_rejects_oversized_or_pdf_inputs():
    body=bounded_body('structured','unit');body['generationConfig']['maxOutputTokens']=MAX_OUTPUT+1
    with pytest.raises(ValueError):validate_body(body)
    body=bounded_body('image','unit');body['contents'][0]['parts'][1]['inlineData']['mimeType']='application/pdf'
    with pytest.raises(ValueError):validate_body(body)

def row(code='unreadable',confidence=.95):
    return dict(values=dict(item_code=code),code_context=dict(value=code,evidence=[dict(text=code,confidence=confidence)],presence='column_present'),code_choice={},group='Goods')

def test_word_alone_never_blacklists_a_real_printed_sku():
    source=row();before=deepcopy(source);assert resolve(source)['code']=='unreadable' and source==before
    source['code_assessment']=dict(kind='test_placeholder',source='verified_synthetic_fixture_manifest',reason='UNIT synthetic fixture')
    with pytest.raises(ValueError,match='无法识别'):resolve(source)
    assert source['values']['item_code']=='unreadable'

def test_low_quality_keeps_original_and_requires_review():
    source=row('AB-123',.2);original=deepcopy(source)
    with pytest.raises(ValueError,match='待人工核对'):resolve(source)
    assert source==original
    source['code_choice']=dict(mode='printed',value='AB-123',reviewer='UNIT reviewer',reason='Checked synthetic original')
    assert resolve(source)['code']=='AB-123'

def test_existing_human_confirmation_is_not_invalidated():
    source=row('AB-123',.2);source['confirmation']=dict(reviewer='Already reviewed',signature=digest(source['values']),code_signature=code_signature(source))
    before=deepcopy(source);assert resolve(source)['code']=='AB-123' and source==before

def test_unclear_candidate_never_allocates_or_becomes_absent(export_case):
    from quickdice.review_export import preview_codes
    store,company,_,_,_,lines=export_case
    lines[0].update(row('unreadable',.1));before=deepcopy(store.stock_rules(company))
    preview=preview_codes(store,company,lines)[0]
    assert preview['source']=='pending' and not preview['code'] and '无法识别' in preview['error']
    assert store.stock_rules(company)==before


def test_quick_page_has_no_visible_prices_or_test_modes(review_case):
    app,win,r,_,_=review_case;c=win.model_center
    from quickdice.ui.navigation import Page
    win.nav.setCurrentRow(Page.AI);c.tabs.setCurrentIndex(1);app.processEvents()
    assert c.quick_table.isVisible() and c.quick_table.rowCount()==5
    assert not c.mode.isVisible() and not c.test_budget.isVisible() and not c.model_table.isVisible()
    assert c.test_button.text()=='验证模型' and not c.apply_model_button.isEnabled()

def test_company_switch_does_not_show_another_models_success(review_case):
    app,win,r,_,_=review_case;c=win.model_center
    c.store.upsert('1','gemini','unit','Unit',None,{})
    c.store.save_tests('1','gemini','unit',{k:dict(status='passed',simulated=False) for k in ('accessible','text','image','structured','invoice')})
    c.company_changed();win.company_box.setEditText('OTHER UNIT COMPANY');win._activate_company();app.processEvents()
    assert c.quick_table.item(1,1).text()=='未测试' and not c.apply_model_button.isEnabled()

def test_killed_quick_worker_retains_unknown_cost_and_failed_state(catalog):
    from quickdice.vision.quick_probe import recover_interrupted
    ident=catalog.experiment('A','gemini','unpriced-flash','quick',20,'0')
    detail=dict(steps=dict(image=dict(status='running',simulated=True)),approved=True,actor='UNIT',requests=3,estimated_usd=None)
    catalog.finish(ident,'running',detail,'0')
    recover_interrupted(catalog,'A','gemini','unpriced-flash')
    saved=catalog.records('A')[0];record=json.loads(saved['details'])
    assert saved['state']=='interrupted_or_failed' and record['estimated_usd'] is None and record['requests']==3
    assert record['steps']['image']['status']=='failed_or_interrupted' and record['steps']['image']['simulated']

def test_finished_verification_stays_on_the_tested_model(review_case):
    app,_,r,_,_=review_case;c=r.window.model_center
    c.store.verified('1','gemini',False);c.store.apply_platform('1','gemini')
    for model in ('first-model','zzz-model'):c.store.upsert('1','gemini',model,model,None,{})
    steps={k:dict(status='passed',simulated=True) for k in ('accessible','text','image','structured','invoice')}
    c.store.save_tests('1','gemini','zzz-model',steps);c.profile_changed();c.test_models.setCurrentIndex(c.test_models.findData('zzz-model'))
    class CompletedProcess:
        def readAllStandardOutput(self):return (json.dumps(dict(ok=True,result=dict(steps=steps,simulated=True)))+'\n').encode()
        def deleteLater(self):pass
    c.process=CompletedProcess();c.buffer='';c.event_buffer='';c.probe_mode='quick';c.finished()
    assert c.test_model.text()=='zzz-model' and c.test_models.currentData()=='zzz-model'
    assert '模拟' in c.quick_table.item(1,1).text() and not c.apply_model_button.isEnabled()

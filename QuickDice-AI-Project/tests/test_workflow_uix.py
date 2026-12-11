"""Workflow/UI tests. All documents, keys and model responses are synthetic fixtures."""
import json,time
from pathlib import Path
import pytest
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest
from quickdice.storage import Store
from quickdice.ui.window import MainWindow
from quickdice.ui.navigation import Page,TITLES
from quickdice.ui.folder_setup import validate_folders
from quickdice.vision.model_catalog import CatalogStore,run_experiment,synthetic_body
from quickdice.vision.registry import PROVIDERS


def settle(win,app):
    deadline=time.monotonic()+8
    while time.monotonic()<deadline:
        app.processEvents();QTest.qWait(10)
        if not win.folder_setup.timer.isActive() and win.folder_setup.thread is None:return
    pytest.fail('Background folder validation did not settle')


@pytest.fixture
def workflow(tmp_path):
    app=QApplication.instance() or QApplication([])
    win=MainWindow(Store(tmp_path/'app.sqlite3'));win.show()
    win.company_box.setEditText('SYNTHETIC UIX A');win._activate_company()
    yield app,win,tmp_path
    settle(win,app);win.close();app.processEvents()


def configure(win,root):
    for key,entry in win.path_inputs.items():
        path=root/key;path.mkdir(parents=True,exist_ok=True);entry.setText(str(path))
    win._persist_paths()


def test_order_company_control_and_agent_sections(workflow):
    app,win,_=workflow
    assert TITLES==('配置','模型','ERP 录入','异常')
    assert tuple(b.text() for b in win.nav.buttons)==TITLES
    assert win.page_widgets[Page.CONFIG].isAncestorOf(win.company_box)
    assert win.model_center.tabs.count()>=1   # 编码规则已移入抽屉；平台与测试已并排显示
    assert not win.stock_search.isVisible() and not win.mode_badge.isVisible()
    win.nav.setCurrentRow(Page.DASHBOARD);app.processEvents()
    # 用户 2026-11-20：顶栏不再重复显示公司名，账套标签从布局摘掉（pages.py）
    assert not win.company_tag.isVisible() and not win.company_box.isVisible()
    assert not hasattr(win.model_center, 'developer_toggle')   # 开发者诊断已移除


def test_auto_validation_saves_three_paths_and_real_lazy_trees(workflow):
    app,win,root=workflow;configure(win,root/'company-A');settle(win,app)
    assert win.folder_setup.matches()
    for key,tree in win.directory_trees.items():
        path=win.path_inputs[key].text()
        assert getattr(win.store.config(win.company_id),key)==path
        assert tree.model().isReadOnly() and Path(tree.model().rootPath())==Path(path)
    assert '三个目录已配置完成' in win.folder_feedback.text()
    nested=Path(win.path_inputs['invoice_root'].text())/'level-one'/'COST CENTER DEEP'
    nested.mkdir(parents=True);(nested/'synthetic.pdf').write_bytes(b'SYNTHETIC PDF SCAN FIXTURE')
    win.service.scan(win.company_id,win._current_config())
    task=win.store.tasks(win.company_id)[0]
    assert task['cost_center']=='COST CENTER DEEP'


def test_invalid_path_does_not_overwrite_last_valid_configuration(workflow):
    app,win,root=workflow;configure(win,root/'valid');settle(win,app)
    original=win.store.config(win.company_id).output_root
    unsafe=win.path_inputs['invoice_root'].text()+'/inside-input'
    win.path_inputs['output_root'].setText(unsafe);win._persist_paths();settle(win,app)
    assert not win.folder_setup.matches() and win.path_inputs['output_root'].text()==unsafe
    win._save_config(silent=True)
    assert win.store.config(win.company_id).output_root==original
    assert not Path(unsafe).exists()


def test_company_switch_during_pending_validation_keeps_isolation(workflow):
    app,win,root=workflow;configure(win,root/'A')
    first=win.company_id;win.company_box.setEditText('SYNTHETIC UIX B');win._activate_company()
    configure(win,root/'B');settle(win,app)
    assert win.folder_setup.matches()
    assert win.store.config(first).invoice_root==''
    assert win.store.config(win.company_id).invoice_root==str(root/'B'/'invoice_root')


def test_restart_recovers_company_page_and_invalid_draft(workflow):
    app,win,root=workflow;configure(win,root/'persist');settle(win,app)
    valid=win.store.config(win.company_id).invoice_root
    win.path_inputs['invoice_root'].setText(str(root/'missing'));win._persist_paths();settle(win,app)
    win.nav.setCurrentRow(Page.DASHBOARD);company=win.company_id
    win.close();app.processEvents()
    restored=MainWindow(Store(root/'app.sqlite3'));restored.show();settle(restored,app)
    assert restored.company_id==company and restored.nav.currentRow()==Page.DASHBOARD
    assert restored.path_inputs['invoice_root'].text()==str(root/'missing')
    assert restored.store.config(company).invoice_root==valid
    restored.close();app.processEvents()


def test_unverified_platform_cannot_start_model_test(workflow,monkeypatch):
    _,win,_=workflow;center=win.model_center;calls=[]
    monkeypatch.setattr(win.invoice_review.ai_settings.vault,'get',lambda *_:'SYNTHETIC KEY')
    monkeypatch.setattr(win,'_error',calls.append)
    center.start('image')
    assert center.process is None and calls and '验证并应用平台' in calls[0]
    assert not center.test_button.isEnabled()


def test_registry_never_implies_adapter_and_no_fake_endpoints():
    assert len(PROVIDERS)==11
    assert [p.id for p in PROVIDERS if p.adapter=='vision']==['gemini','deepseek']
    assert [p.id for p in PROVIDERS if p.adapter=='metadata']==[]
    assert all(not p.base_url or p.base_url.startswith('https://') for p in PROVIDERS)
    assert next(p for p in PROVIDERS if p.id=='azure').base_url==''


def test_simulated_verification_and_tests_never_enable_production_default(tmp_path):
    store=CatalogStore(tmp_path/'models.sqlite3');store.profiles('A');store.verified('A','gemini',simulated=True)
    with pytest.raises(ValueError):store.apply_platform('A','gemini')
    store.verified('A','gemini');store.apply_platform('A','gemini')
    store.upsert('A','gemini','gemini-2.5-flash','Synthetic fixture',None,{})
    stages={k:dict(status='passed',simulated=True) for k in ('accessible','text','image','structured','invoice')}
    store.save_tests('A','gemini','gemini-2.5-flash',stages)
    with pytest.raises(ValueError):store.apply_model('A','gemini','gemini-2.5-flash')
    assert store.default('A') is None


def test_default_requires_all_stages_and_invalidation_retains_history(tmp_path):
    store=CatalogStore(tmp_path/'models.sqlite3');store.profiles('A');store.verified('A','gemini');store.apply_platform('A','gemini')
    store.upsert('A','gemini','gemini-2.5-flash','Synthetic state fixture',None,{})
    stages={k:dict(status='passed') for k in ('accessible','text','image','structured')}
    store.save_tests('A','gemini','gemini-2.5-flash',stages)
    with pytest.raises(ValueError):store.apply_model('A','gemini','gemini-2.5-flash')
    store.save_tests('A','gemini','gemini-2.5-flash',dict(invoice=dict(status='passed')))
    store.apply_model('A','gemini','gemini-2.5-flash')
    assert store.default('A') and store.default('B') is None
    store.invalidate('A','gemini')
    assert store.default('A') is None and store.records('A')[0]['state']=='prior_tests_archived'


def test_custom_endpoint_is_configuration_only_and_cannot_apply(tmp_path):
    store=CatalogStore(tmp_path/'models.sqlite3');store.ensure_registry('A')
    profile=next(p for p in store.profiles('A') if p['kind']=='compatible')['id']
    with pytest.raises(ValueError):store.endpoint('A',profile,'https://unit.invalid/v1?api_key=SYNTHETIC')
    store.endpoint('A',profile,'https://unit.invalid/v1');assert store.setup('A',profile)['endpoint']=='https://unit.invalid/v1'
    store.verified('A',profile)
    with pytest.raises(ValueError):store.apply_platform('A',profile)


def test_minimal_invoice_probe_is_built_in_synthetic_and_keeps_schema():
    body=synthetic_body('invoice','gemini-test')
    assert body['generationConfig']['responseJsonSchema']['required']==['invoice_no','invoice_total']
    assert 'synthetic' in body['contents'][0]['parts'][0]['text'].lower()
    assert any('inlineData' in p for p in body['contents'][0]['parts'])


def test_minimal_invoice_suite_uses_five_synthetic_requests_only(tmp_path):
    class Vault:
        def get(self,*_):return 'SYNTHETIC_KEY'
    class Transport:
        simulated=True
        def __init__(self):self.requests=[]
        def get(self,*args):
            self.requests.append('metadata');return dict(name='models/gemini-test',inputTokenLimit=1000)
        def generate(self,model,body,key):
            self.requests.append(body)
            props=body['generationConfig'].get('responseJsonSchema',{}).get('properties',{})
            value=json.dumps(dict(invoice_no='SYNTHETIC-001',invoice_total='12.34')) if 'invoice_no' in props else json.dumps(dict(marker='READY')) if props else '7' if any('inlineData' in p for p in body['contents'][0]['parts']) else 'READY'
            return dict(candidates=[dict(finishReason='STOP',content=dict(parts=[dict(text=value)]))],usageMetadata=dict(promptTokenCount=10,totalTokenCount=12))
    store=CatalogStore(tmp_path/'models.sqlite3');store.profiles('A');transport=Transport()
    result=run_experiment(store,Vault(),'A','gemini','invoice_suite','gemini-test','SYNTHETIC ACTOR',True,5,'1',dict(model='gemini-test',input='1',output='1'),transport=transport)
    assert len(transport.requests)==5 and result['simulated'] and not result['financial_invoice_uploaded']
    assert all(result['steps'][k]['status']=='passed' for k in ('accessible','text','image','structured','invoice'))
    with pytest.raises(ValueError):store.apply_platform('A','gemini')


def test_secure_key_ui_crud_stays_out_of_configuration_files(workflow):
    _,win,root=workflow;center=win.model_center
    class Vault:
        def __init__(self):self.values={}
        def put(self,company,profile,value):self.values[company,profile]=value
        def get(self,company,profile):return self.values.get((company,profile))
        def delete(self,company,profile):self.values.pop((company,profile),None)
    vault=Vault();win.invoice_review.ai_settings.vault=vault
    center.key.setText('SYNTHETIC-UIX-KEY');center.save_key()
    assert not center.key.text() and vault.get('1','gemini')=='SYNTHETIC-UIX-KEY'
    for path in root.glob('*.sqlite3'):assert b'SYNTHETIC-UIX-KEY' not in path.read_bytes()
    center.remove_key();assert vault.get('1','gemini') is None
    assert not center.store.setup('1','gemini')['applied']


def test_readonly_rule_preflight_blocks_incomplete_replacement(workflow):
    app,win,root=workflow;configure(win,root/'rules');settle(win,app)
    assert win._rules_ready()
    win.stock_table.cellWidget(0,1).setChecked(False)
    win.stock_table.cellWidget(0,3).setText('')
    win._refresh_workflow()
    assert not win._rules_ready() and not win.start_local_button.isEnabled()
    assert win.store.stock_rules(win.company_id)[0]['enabled']==1
    win.stock_table.cellWidget(0,1).setChecked(True)


def test_model_probe_locks_platform_and_model_selection(workflow):
    _,win,_=workflow;center=win.model_center;previous=center.selected()
    center.process=object()
    try:
        center.probe_controls(True);center.choose_provider(1)
        assert center.selected()==previous and not (getattr(center,'platform_pane',None) or center.tabs.widget(0)).isEnabled()
        assert not center.test_profiles.isEnabled() and not center.model_table.isEnabled()
    finally:center.process=None;center.probe_controls(False);center.profile_changed()


def test_failed_configuration_does_not_claim_default_was_applied(workflow,monkeypatch):
    _,win,_=workflow;center=win.model_center;messages=[]
    monkeypatch.setattr(center.store,'require_model',lambda *_:None)
    monkeypatch.setattr(win,'_error',messages.append)
    win.invoice_review.ai_settings.budget.setText('NOT A NUMBER')
    center.apply_model()
    assert messages and center.store.default(win.company_id) is None


def test_close_with_pending_validation_preserves_draft_without_starting_worker(workflow):
    app,win,root=workflow;settle(win,app)
    configure(win,root/'close-draft')
    assert win.folder_setup.timer.isActive() and win.folder_setup.thread is None
    win.close()
    assert not win.folder_setup.timer.isActive() and win.folder_setup.thread is None
    draft=win.ui_state.get('draft_paths',win.company_id)
    assert draft['invoice_root']==str(root/'close-draft'/'invoice_root')

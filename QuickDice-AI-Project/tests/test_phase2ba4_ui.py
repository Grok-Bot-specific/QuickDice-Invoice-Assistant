import json
from hashlib import sha256
from pathlib import Path
from test_workflow_uix import workflow,configure,settle
from quickdice.ui.navigation import Page

def test_dashboard_fast_results_and_company_isolation(workflow):
    app,win,root=workflow;configure(win,root/'company');settle(win,app)
    company=win.company_id;config=win.store.config(company)
    source=Path(config.invoice_root)/'synthetic.pdf'
    base=Path(config.output_root)/('company-'+sha256(str(company).encode()).hexdigest()[:16])/'fast-seven'
    base.mkdir(parents=True)
    index=dict(company=str(company),root=config.invoice_root,simulated=False,files=[dict(source=str(source),status='generated_with_warnings',excel=dict(output=str(base/'synthetic.xlsx'),warnings=['Unit inferred']))])
    (base/'latest.json').write_text(json.dumps(index),encoding='utf8')
    win.nav.setCurrentRow(Page.DASHBOARD);win._refresh_fast_status();app.processEvents()
    assert win.recent_invoices.item(0,1).text()=='已生成 Excel，附警告'
    assert '未标记财务审核完成' in win.batch_overview.text()
    assert win.open_fast_output.text()=='打开结果目录'
    win.company_box.setEditText('SYNTHETIC SECOND');win._activate_company();win._refresh_workspace()
    assert win.recent_invoices.rowCount()==0

def test_start_button_uses_fast_scan_handler(workflow,monkeypatch):
    app,win,root=workflow;configure(win,root/'start');settle(win,app)
    calls=[]
    monkeypatch.setattr('quickdice.fast_batch.choose_model',lambda *_:dict(profile='gemini',model='synthetic',capabilities={},output_limit=12))
    monkeypatch.setattr(win,'_start_job',lambda work,done:calls.append((work,done)))
    win.start_local_button.click();assert len(calls)==1


def test_erp_preflight_button_is_available(workflow):
    _app,win,_root=workflow
    assert win.erp_preflight_button.text()=='ERP 预检'

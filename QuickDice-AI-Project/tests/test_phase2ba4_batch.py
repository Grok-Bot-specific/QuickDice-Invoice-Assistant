from copy import deepcopy
import json
from pathlib import Path
import pytest
from quickdice.fast_batch import execute
from quickdice.domain import CompanyConfig
from test_phase2ba3_fast_live import case,output

def arguments(case,store,company):
    config=CompanyConfig(invoice_root=case['manifest']['root'],output_root=str(case['output_root']),template_path=str(case['template']))
    store.save_config(company,config)
    return dict(store=store,company=company,config=config,manifest=case['manifest'],selected=dict(profile='gemini',model='synthetic',capabilities={'native_pdf':True},output_limit=1024),authorized=True,actor='SYNTHETIC QA',vault=case['vault'])

def test_full_folder_repeat_and_source_audit(case,store,company):
    # 每张票 = 初次识别 + 一次独立复验，所以 2 张票共 4 次调用（复验是 11-21 新增的）
    calls=[]
    def transport(*_):calls.append(1);return output()
    args=arguments(case,store,company)
    first=execute(**args,transport=transport)
    assert len(calls)==4 and len(first['files'])==2 and all('excel' in r for r in first['files'])
    # R-03：再扫一次，已识别的 SHA 直接跳过，不再调用
    skipped=execute(**args,transport=transport)
    assert len(calls)==4 and skipped.get('skipped_recognized') and skipped['files']==[]
    # 「再次识别」force=True：用户明确要求重识别，每张票真的重新请求（初次 + 复验），新结果覆盖旧结果
    # （2026-11-22 用户：再次识别的数据要覆盖旧数据；原来走缓存复用，实际什么都没重识别）
    second=execute(**args,transport=transport,force=True)
    assert len(calls)==8
    assert len(second['files'])==2 and all('excel' in r for r in second['files'])
    assert all(r['excel']['code_allocations']==0 for r in second['files'])
    assert all(Path(r['result']).exists() for r in second['files'])

def test_batch_authorization_and_modified_scope_precede_vault(case,store,company):
    args=arguments(case,store,company);calls=[]
    with pytest.raises(ValueError):execute(**dict(args,authorized=False),transport=lambda *_:calls.append(1))
    args['manifest']=deepcopy(args['manifest']);args['manifest']['files'][0]['sha256']='wrong'
    with pytest.raises(ValueError):execute(**args,transport=lambda *_:calls.append(1))
    assert not calls and case['vault'].reads==0

def test_failure_and_pause_resume_do_not_duplicate_calls(case,store,company):
    calls=[];stop=[False]
    def transport(*_):
        calls.append(1);stop[0]=True;return output()
    args=arguments(case,store,company)
    result=execute(**args,transport=transport,cancelled=lambda:stop[0])
    assert len(result['files'])==2 and len(calls)==1
    stop[0]=False
    def resume(*_):calls.append(1);return output()
    result=execute(**args,transport=resume)
    # 第 1 张的初次结果复用缓存不重发；剩下 = 第 1 张复验 + 第 2 张初次 + 第 2 张复验
    assert len(calls)==4 and all('excel' in r for r in result['files'])

def test_key_is_not_in_batch_records(case,store,company):
    result=execute(**arguments(case,store,company),transport=lambda *_:output())
    assert 'SYNTHETIC-KEY-ONLY' not in json.dumps(result)

def test_unwritable_output_does_not_abort_remaining_invoice(case,store,company,monkeypatch):
    from quickdice import fast_batch
    original=fast_batch.export_printed;attempts=[]
    def export(**kwargs):
        attempts.append(1)
        if len(attempts)==1:raise OSError('SYNTHETIC locked file')
        return original(**kwargs)
    monkeypatch.setattr(fast_batch,'export_printed',export)
    monkeypatch.setattr(fast_batch,'write_draft',lambda **_:(_ for _ in ()).throw(OSError('SYNTHETIC output inaccessible')))
    result=execute(**arguments(case,store,company),transport=lambda *_:output())
    assert result['files'][0]['status']=='failed' and 'excel' in result['files'][1]

import json
from pathlib import Path
from hashlib import sha256
import sqlite3
import pytest
from cli_anything.quickdice.quickdice_cli import invoke
from cli_anything.quickdice.utils.quickdice_backend import Backend, ReadOnlyStore, Problem
from cli_anything.quickdice.core.service import dispatch, project_rows, summarize


def response(capsys, args):
    code = invoke(['--json'] + args)
    captured = capsys.readouterr()
    assert not captured.err
    value = json.loads(captured.out)
    assert set(('success','command','data','warnings','errors','schema_version')) <= value.keys()
    assert value['schema_version'] == 'quickdice-cli/v1'
    return code, value


def test_readonly_queries_do_not_modify_configuration(workspace):
    root, _, company, other = workspace
    path = root / 'data/quickdice.sqlite3'; before = path.read_bytes()
    backend = Backend()
    assert backend.active_company()['id'] == company
    assert sum(c['active'] for c in backend.companies()) == 1
    assert Backend(company=other).active_company()['id'] == other
    assert Backend().active_company()['id'] == company
    with pytest.raises(sqlite3.OperationalError):
        with backend.store.connection() as db:
            db.execute('DELETE FROM companies')
    assert path.read_bytes() == before


@pytest.mark.parametrize('command', [
    ['status'], ['company','list'], ['invoice','scan'], ['invoice','status'], ['errors','list'], ['results','path'], []])
def test_query_envelopes_and_no_vault(workspace, capsys, monkeypatch, command):
    from quickdice.fast_batch import ProjectVault
    monkeypatch.setattr(ProjectVault, 'get', lambda *_: pytest.fail('read command accessed credentials'))
    code, value = response(capsys, command)
    assert code == 0 and value['success']


@pytest.mark.parametrize('command', [['invoice','process'], ['not-a-command'], ['--company','bad','status']])
def test_parse_errors_are_json_nonzero(workspace, capsys, command):
    code, value = response(capsys, command)
    assert code == 2 and not value['success'] and value['error_code'] == 'USAGE_ERROR'


def test_process_missing_model_does_not_touch_vault(workspace, capsys):
    code, value = response(capsys, ['invoice','process','--all'])
    assert code == 1 and value['error_code'] == 'MODEL_NOT_READY'


def test_exception_never_discloses_secret(workspace, capsys, monkeypatch):
    def bad(*_): raise RuntimeError('SECRET-TEST-VALUE and provider body')
    monkeypatch.setattr(Backend, 'context', bad)
    code, value = response(capsys, ['--verbose','status'])
    assert code != 0 and 'SECRET-TEST-VALUE' not in json.dumps(value)
    assert value['diagnostics'] == {'exception_type':'RuntimeError'}


def test_wrong_company_result_rejected(workspace):
    backend = Backend(); company, config = backend.context()
    path = backend.company_output(company['id'], config) / 'fast-seven/latest.json'
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(dict(company='999', root=config.invoice_root, files=[])), encoding='utf8')
    with pytest.raises(Problem, match='不一致'): dispatch(backend, 'invoice status')


def test_changed_folder_does_not_reuse_former_folder_results(workspace):
    backend=Backend(); company,config=backend.context()
    path=backend.company_output(company['id'],config)/'fast-seven/latest.json'
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(dict(company=str(company['id']),root=str(Path(config.invoice_root)/'former'),files=[])),encoding='utf8')
    data=dispatch(backend,'invoice status')
    assert data['found']==2 and data['pending']==2 and data['excel_generated']==0


def test_hash_changed_new_version_pending(workspace):
    backend = Backend(); _, config = backend.context(); manifest = backend.scan(config)
    old = dict(manifest['files'][0], sha256='old', status='generated', excel={'rows':99})
    rows = project_rows(manifest, {'files':[old]})
    assert rows[0]['status'] == 'pending' and rows[0]['item_rows'] == 0


def test_missing_or_changed_output_requires_attention(workspace, tmp_path):
    backend = Backend(); _, config = backend.context(); manifest = backend.scan(config)
    path = tmp_path/'result.xlsx'; path.write_bytes(b'changed')
    old = dict(manifest['files'][0], status='generated', excel={'output':str(path),'output_sha256':'old','rows':1})
    assert project_rows(manifest, {'files':[old]})[0]['status'] == 'needs_attention'
    path.unlink()
    assert project_rows(manifest, {'files':[old]})[0]['status'] == 'needs_attention'


def test_partial_batch_nonzero_and_never_financially_reviewed(workspace, capsys, monkeypatch):
    def partial(self, manifest, company, config, cancelled):
        return dict(files=[dict(r,status='failed',error='PDF 读取失败') for r in manifest['files']]), 0
    monkeypatch.setattr(Backend, 'process', partial)
    code, value = response(capsys, ['invoice','process','--all'])
    assert code == 1 and value['error_code'] == 'BATCH_INCOMPLETE'
    assert value['data']['failed'] == 2 and not value['data']['financial_reviewed']


def test_corrupt_pdf_scan_reports_failure(workspace, capsys):
    root, *_ = workspace
    (root/'in/bad.pdf').write_bytes(b'NOT PDF')
    code, value = response(capsys, ['invoice','scan'])
    assert code == 1 and value['data']['pdf_count'] == 3 and value['data']['file_errors'] == 1


def test_live_status_uses_existing_journal(workspace, monkeypatch):
    from quickdice.fast_prompt import PROMPT
    backend = Backend(); company, config = backend.context(); manifest = backend.scan(config)
    monkeypatch.setattr(Backend,'model',lambda *_: {'model':'test-model'})
    output = Path(config.output_root); output.mkdir()
    (output/f"phase2a4-company-{company['id']}.lock").write_text('SYNTHETIC LOCK')
    journal = backend.company_output(company['id'], config)/'phase2ba3-ai/test/batch.json'
    journal.parent.mkdir(parents=True)
    journal.write_text(json.dumps(dict(company=str(company['id']),root=config.invoice_root,model='test-model',
        rule_fingerprint='seven-fields-a4-v1',prompt_sha256=sha256(PROMPT.encode()).hexdigest(),
        files={'x':dict(manifest['files'][0],status='in_flight')})),encoding='utf8')
    data = dispatch(backend,'invoice status')
    assert data['processing'] == 1 and data['pending'] == 1


def test_cancel_nonzero(workspace, capsys, monkeypatch):
    import signal
    def cancelled(self, manifest, company, config, stop):
        signal.getsignal(signal.SIGINT)(signal.SIGINT, None)
        assert stop()
        return dict(files=[]), 0
    monkeypatch.setattr(Backend,'process',cancelled)
    code,value = response(capsys,['invoice','process','--all'])
    assert code == 130 and value['error_code'] == 'CANCELLED'


def test_core_engine_is_called_not_reimplemented(workspace, monkeypatch):
    from quickdice import fast_batch
    calls=[]; backend=Backend(); company, config=backend.context(); manifest=backend.scan(config)
    monkeypatch.setattr(Backend,'model',lambda *_: {'model':'synthetic'})
    def execute(**kwargs):
        calls.append(kwargs)
        return {'files':[]}
    monkeypatch.setattr(fast_batch,'execute',execute)
    backend.process(manifest,company['id'],config,lambda:False)
    assert len(calls)==1 and calls[0]['manifest'] is manifest
    assert calls[0]['authorized'] is True and calls[0]['store'].path==backend.store.path
    assert 'transport' not in calls[0] and 'vault' not in calls[0]


def test_repl_uses_same_commands_and_does_not_store_history(workspace, monkeypatch, capsys):
    import sys, os
    from cli_anything.quickdice.utils.repl_skin import ReplSkin
    lines=iter(['help','--json company list','quit'])
    monkeypatch.setattr(sys.stdin,'isatty',lambda:True)
    monkeypatch.setattr(ReplSkin,'create_prompt_session',lambda self:None)
    def get_input(self,*_):
        assert self.history_file==os.devnull
        return next(lines)
    monkeypatch.setattr(ReplSkin,'get_input',get_input)
    assert invoke([])==0
    text=capsys.readouterr().out
    assert 'SYNTHETIC COMPANY' in text and 'No ERP access' in text

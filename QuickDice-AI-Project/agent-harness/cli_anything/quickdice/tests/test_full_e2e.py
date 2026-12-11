"""Installed subprocess tests; actual core reads, no network/financial data upload."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import pytest


def _resolve_cli(name):
    path=shutil.which(name)
    if path:
        print(f'[_resolve_cli] Using installed command: {path}')
        return [path]
    if os.environ.get('CLI_ANYTHING_FORCE_INSTALLED')=='1':
        raise RuntimeError('Install the harness and add its environment Scripts directory to PATH')
    return [sys.executable,'-m','cli_anything.quickdice']


class TestCLISubprocess:
    def _run(self,args,env=None):
        return subprocess.run(_resolve_cli('cli-anything-quickdice')+args,
                              env=env,capture_output=True,text=True,encoding='utf8',timeout=120)

    @pytest.mark.parametrize('command',[
        ['status'],['company','list'],['invoice','scan'],['invoice','status'],['errors','list'],['results','path']])
    def test_seven_read_surfaces(self,workspace,command):
        result=self._run(['--json']+command)
        assert result.returncode==0, result.stdout
        data=json.loads(result.stdout)
        assert data['success'] and data['command']==' '.join(command)
        assert not result.stderr

    def test_help(self):
        result=self._run(['--help'])
        assert result.returncode==0 and 'No ERP access' in result.stdout

    def test_failed_process_exit_code(self,workspace):
        result=self._run(['--json','invoice','process','--all'])
        assert result.returncode!=0 and json.loads(result.stdout)['error_code']=='MODEL_NOT_READY'

    def test_invalid_company(self,workspace):
        result=self._run(['--json','--company','999','status'])
        assert result.returncode!=0 and json.loads(result.stdout)['error_code']=='COMPANY_NOT_FOUND'

    def test_missing_backend(self,workspace):
        root,*_=workspace; env=dict(os.environ,QUICKDICE_PROJECT_ROOT=str(root/'missing'))
        result=self._run(['--json','status'],env=env)
        assert result.returncode!=0 and not json.loads(result.stdout)['success']

    def test_subprocess_actual_pdf_scan(self,workspace):
        result=self._run(['--json','invoice','scan']); data=json.loads(result.stdout)['data']
        assert data['pdf_count']==2 and data['page_count']==2 and data['new_files']==2
        assert all(len(r['sha256'])==64 for r in data['files'])

    def test_query_can_see_actual_export_core_output(self,workspace):
        from quickdice.fast_ai import NESTED,ITEM_KEYS
        from quickdice.fast_live import normalize
        from quickdice.fast_official import export_printed
        from cli_anything.quickdice.utils.quickdice_backend import Backend
        from openpyxl import load_workbook
        root, store, company, _=workspace; backend=Backend(); _,config=backend.context()
        manifest=backend.scan(config); f=manifest['files'][0]
        payload={k:{field:None for field in fields} for k,fields in NESTED.items()}
        item={k:None for k in ITEM_KEYS}
        item.update(code='000-SYNTHETIC',code_status='printed',original_description='SYNTHETIC BEARING',
                    english_description='SYNTHETIC BEARING',quantity='2',unit_price='3.500',original_uom='EA',
                    unit='EA',excel_uom=1,source_page=1,source_row_no='1')
        payload['items']=[item]
        candidate=normalize(payload,str(company),f['sha256'],'SYNTHETIC',[1],True)
        excel=export_printed(company=company,invoice_root=config.invoice_root,output_root=config.output_root,
            reference_root='',template=config.template_path,source=f['source'],candidate=candidate,
            payload=payload,local=None,mapping_confirmed=True,allow_synthetic=True,fast=True,store=store)
        book=load_workbook(excel['output']); sheet=book.active
        assert sheet.max_column==17 and sheet.max_row==2 and sheet['D2'].value==1
        assert sheet['B2'].value=='000-SYNTHETIC' and sheet['J2'].value=='EA' and sheet['Q2'].value==2
        assert sheet['E2'].number_format=='0.000'
        book.close()
        print('Synthetic native-core XLSX:',excel['output'])
        # Mark fixture index simulated; normal CLI MUST reject synthetic results
        # rather than mixing test data with genuine production candidates.
        path=backend.company_output(company,config)/'fast-seven/latest.json';path.parent.mkdir(parents=True)
        path.write_text(json.dumps(dict(company=str(company),root=config.invoice_root,simulated=True,
            files=[dict(f,status='generated',excel=excel)])),encoding='utf8')
        result=self._run(['--json','invoice','status'])
        assert result.returncode!=0 and json.loads(result.stdout)['error_code']=='RESULT_SCOPE_MISMATCH'

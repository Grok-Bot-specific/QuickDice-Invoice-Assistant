from copy import deepcopy
import pytest
from quickdice.batch_cloud import fingerprint,validate_scope


def case(tmp_path):
    manifest=dict(root=str(tmp_path),complete=True,directory_errors=[],files=[dict(relative_path='a.pdf',sha256='a'*64,pages=2)])
    providers=[dict(provider='gemini',profile='one',model='model-a'),dict(provider='deepseek',profile='two',model='model-b')]
    consent=dict(approved=True,actor='UNIT reviewer',fingerprint=fingerprint('A',manifest,providers))
    return manifest,providers,consent


def test_consent_is_exact_scope_and_company_bound(tmp_path):
    manifest,providers,consent=case(tmp_path)
    assert validate_scope('A',manifest,providers,consent)
    for alteration in ('company','page','sha','model','actor'):
        m,p,c=deepcopy(manifest),deepcopy(providers),deepcopy(consent);company='A'
        if alteration=='company':company='B'
        elif alteration=='page':m['files'][0]['pages']=3
        elif alteration=='sha':m['files'][0]['sha256']='b'*64
        elif alteration=='model':p[0]['model']='other'
        else:c['actor']=''
        with pytest.raises(ValueError):validate_scope(company,m,p,c)


def test_incomplete_scan_cannot_be_authorized_as_complete(tmp_path):
    manifest,providers,consent=case(tmp_path);manifest['complete']=False;manifest['directory_errors']=[{'path':'locked'}]
    with pytest.raises(ValueError,match='扫描不完整'):validate_scope('A',manifest,providers,consent)


def test_failed_pdf_stays_in_manifest_without_blocking_other_files(tmp_path):
    manifest,providers,_=case(tmp_path)
    manifest['files'].append(dict(relative_path='bad.pdf',sha256=None,pages=None,status='failed'))
    consent=dict(approved=True,actor='UNIT reviewer',fingerprint=fingerprint('A',manifest,providers))
    assert validate_scope('A',manifest,providers,consent)
    consent['approved']='yes'
    with pytest.raises(ValueError,match='明确'):validate_scope('A',manifest,providers,consent)


def test_scope_rejects_invalid_hash_and_unknown_models(tmp_path):
    manifest,providers,consent=case(tmp_path);manifest['files'][0]['sha256']='not-a-sha256'
    consent['fingerprint']=fingerprint('A',manifest,providers)
    with pytest.raises(ValueError,match='哈希'):validate_scope('A',manifest,providers,consent)
    manifest,providers,consent=case(tmp_path);providers[0]['model']=''
    consent['fingerprint']=fingerprint('A',manifest,providers)
    with pytest.raises(ValueError,match='模型'):validate_scope('A',manifest,providers,consent)

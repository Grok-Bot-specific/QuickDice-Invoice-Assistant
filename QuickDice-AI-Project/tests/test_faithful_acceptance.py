"""Unit cases are synthetic. Cached real-evidence cases below are explicitly marked."""
from copy import deepcopy
from dataclasses import asdict
import json
from pathlib import Path
import pytest
from quickdice.ocr.schema import Token,Value,Invoice,BASIC_FIELDS,ITEM_FIELDS,PageResult
from quickdice.ocr.finance import validate,diagnostic_snapshot
from quickdice.ocr.extraction import proposals
from quickdice.ocr.provenance import isolate_sources,audit_confirmations,confirmation_valid,correction_overlay,import_comparison
from quickdice.ocr.ground_truth import candidate_workspace,evaluate_scopes

ROOT=Path(__file__).resolve().parents[1]


def fixture():
    doc=Invoice('SYNTHETIC.pdf','synthetic-sha','UNIT',[PageResult(1,'Scanned PDF',100,100,'')],simulated=True)
    doc.fields={k:Value() for k in BASIC_FIELDS}
    doc.fields.update(amount_before_tax=Value('100'),vat_amount=Value('15'),invoice_total=Value('116'),currency=Value('SAR'))
    item={k:Value() for k in ITEM_FIELDS}
    item.update(quantity=Value('2'),unit_price=Value('49'),line_amount=Value('100'),vat_rate=Value('15'),vat=Value('15.01'),gross_amount=Value('115.02'))
    doc.items=[item];return doc


def test_all_money_diagnostics_are_read_only_and_never_balance():
    doc=fixture();before=deepcopy((doc.fields,doc.items));checks=validate(doc)
    assert (doc.fields,doc.items)==before
    assert any(c['code']=='line.0.net' and c['status']=='suspicious' for c in checks)
    assert all(c['read_only'] and not c['confirmed'] for c in checks)
    assert doc.fields['invoice_total'].value=='116' and doc.items[0]['vat'].value=='15.01'


def test_threshold_changes_severity_only_never_confirms_conflict():
    doc=fixture();a=deepcopy(validate(doc,'0'));b=validate(doc,'100')
    assert [c['status'] for c in a]==[c['status'] for c in b]
    assert next(c for c in b if c['code']=='invoice.total')['severity']=='information'
    assert next(c for c in b if c['code']=='invoice.total')['requires_review']
    assert doc.fields['invoice_total'].value=='116'


def test_missing_fields_not_filled_by_computation_or_filename():
    doc=fixture();doc.fields['vat_amount'].value=None;doc.fields['invoice_total'].value=None
    doc.filename_candidates={'number':'GUESSED','dates':['2026-10-26']}
    before=deepcopy(doc.fields);validate(doc)
    assert doc.fields==before and doc.fields['supplier_invoice_no'].value is None




def test_candidate_conflicts_have_separate_source_records():
    doc=fixture();field=doc.fields['invoice_total'];field.candidates=['116','115']
    field.candidate_records=[dict(value='115',source='local_region_ocr',evidence=[asdict(Token('115',[.1,.2,.3,.4],.8,'SECOND',1))],confirmed=False)]
    data=doc.to_dict();result=data['fields']['invoice_total']
    assert result['value']=='116' and result['status']=='candidate_conflict'
    assert result['candidate_records'][0]['evidence'][0]['provider']=='SECOND'
    assert result['pdf_verified'] is None and not data['erp_values']
    assert data['source_layers']['calculation_references']['read_only']


def test_date_evidence_excludes_same_row_buyer_name():
    tokens=[Token('BUYER COMPANY',[.1,.16,.46,.18],.9,'UNIT',1),Token('Invoice Date',[.59,.16,.68,.18],.9,'UNIT',1),Token('03/10/2026',[.74,.16,.82,.18],.9,'UNIT',1)]
    found=proposals('invoice_date',tokens)
    assert len(found)==2  # Both D/M interpretations remain candidates.
    assert all([t.text for t in evidence]==['03/10/2026'] for _,evidence in found)
    assert all(evidence[0].box==tokens[2].box for _,evidence in found)


def test_same_token_value_excerpt_retains_full_raw_ocr():
    token=Token('Invoice Total: 116.00',[.1,.1,.5,.2],.9,'UNIT',1)
    value,evidence=proposals('invoice_total',[token])[0]
    assert value=='116.00' and evidence[0].text=='116.00'
    assert evidence[0].raw_text==token.text and evidence[0].box==token.box


def test_legacy_value_confirmation_is_not_pdf_source_confirmation():
    data=fixture().to_dict();truth=candidate_workspace(data)
    cell=truth['fields']['invoice_total'];cell.update(confirmed=True,reviewer='Old checkpoint',page=None,confirmation_source='plan accepted')
    assert not evaluate_scopes(data,truth)['fields']['invoice_total']['assessed']
    audited=audit_confirmations(truth,data)
    assert not audited['fields']['invoice_total']['confirmed']
    assert audited['fields']['invoice_total']['legacy_confirmation']['reviewer']=='Old checkpoint'
    assert truth['fields']['invoice_total']['confirmed']  # Audit cannot mutate historical evidence.


def test_explicit_pdf_confirmation_requires_page_region_and_hash():
    data=fixture().to_dict()
    cell=dict(confirmed=True,reviewer='UNIT reviewer',confirmed_at='2026-10-26',page=1,bbox=[.1,.1,.2,.2],source_sha256=data['sha256'],confirmation_source='human_annotation_ui',page_confirmed=True)
    assert confirmation_valid(cell,data)
    for patch in ({'page':None},{'bbox':None},{'source_sha256':'other'},{'confirmation_source':'calculation'}):
        assert not confirmation_valid(dict(cell,**patch),data)


def test_corrections_survive_rerecognition_without_overwriting_candidates():
    data=fixture().to_dict();records=[dict(field='invoice_total',after_value='printed by human',revision='OLD'),dict(field='items.0.quantity',after_value='5',revision='OLD')]
    before=deepcopy(data);overlay,pending=correction_overlay(records,data,'NEW')
    assert overlay=={'invoice_total':'printed by human'} and pending==[records[1]]
    assert data==before


def test_cross_run_conflicting_ocr_candidates_keep_old_values_and_evidence(tmp_path):
    from quickdice.ocr.result_history import preserve_result
    from quickdice.ocr.pipeline import atomic_json
    old=fixture().to_dict();path=tmp_path/'invoice-faithful.json';atomic_json(path,old)
    new=deepcopy(old);new['fields']['invoice_total']['value']='115'
    new['items'][0]['quantity']['value']='3';before=deepcopy(new)
    result=preserve_result(path,new)
    assert new==before and json.loads(path.read_text('utf-8'))==old
    field=result['fields']['invoice_total']
    assert field['value']=='115' and field['status']=='candidate_conflict'
    assert {r['value'] for r in field['candidate_records']}=={'115','116'}
    assert json.loads(Path(result['previous_result']).read_text('utf-8'))==old
    assert result['items']==new['items']  # Old item indices are never applied.
    atomic_json(path,result)
    replay=preserve_result(path,new)
    assert replay['fields']==result['fields'] and len(list((tmp_path/'history').glob('*.json')))==1


def test_cross_run_merge_rejects_other_company_or_document():
    from quickdice.ocr.result_history import retain_candidates
    data=fixture().to_dict()
    with pytest.raises(ValueError):retain_candidates(data,dict(data,company_id='OTHER'),'unit-snapshot')
    with pytest.raises(ValueError):retain_candidates(data,dict(data,sha256='OTHER'),'unit-snapshot')


@pytest.mark.parametrize('key',['Code','Description'])
def test_erp_import_mismatch_pauses_without_replacement(key):
    prepared=dict(Code='A',Description='Original typo retained');observed=dict(prepared,**{key:'Historical replacement'})
    result=import_comparison(prepared,observed)
    assert result['status']=='paused_manual' and not result['automatic_replacement'] and not result['erp_write']


def cached(prefix):
    return json.loads((ROOT/'docs/phase2a1/results/rapid-en'/prefix/'invoice-2a1.json').read_text('utf-8'))










def test_quality_retry_records_candidates_without_promoting_missing_fields(monkeypatch,tmp_path):
    from quickdice.ocr.pipeline import RecognitionPipeline
    from types import SimpleNamespace
    doc=fixture();doc.fields['invoice_total'].value=None
    doc.tables=[dict(page=1,bbox=[.1,.2,.9,.6],candidate_rows=1,extracted_rows=1)]
    pipeline=object.__new__(RecognitionPipeline)
    pipeline.models=tmp_path;pipeline.dpi=300;pipeline.primary=SimpleNamespace(name='UNIT',fingerprint='UNIT')
    pipeline.cancelled=lambda:False;pipeline.progress=lambda _:None
    pipeline.region=lambda *args:[Token('مجموع ضريبة',[.1,.7,.4,.72],.9,'UNIT',1)]
    monkeypatch.setattr('quickdice.ocr.pipeline.create_provider',lambda *args:SimpleNamespace(name='UNIT',fingerprint='UNIT'))
    monkeypatch.setattr('quickdice.ocr.extraction.proposals',lambda key,tokens:[('116.00',[Token('116.00',[.7,.7,.9,.72],.9,'UNIT',1)])])
    before=doc.fields['invoice_total'].value
    pipeline.quality_rechecks(doc,tmp_path)
    assert doc.fields['invoice_total'].value is before is None
    record=doc.fields['invoice_total'].candidate_records[0]
    assert record['value']=='116.00' and record['evidence'][0]['page']==1 and not record['confirmed']
    assert doc.fields['vat_amount'].value=='15' and doc.fields['vat_amount'].status=='candidate_conflict'

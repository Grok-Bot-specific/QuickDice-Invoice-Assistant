from pathlib import Path
import hashlib,json
import pymupdf
from quickdice.batch_manifest import scan,reusable_result


def make_pdf(path,pages):
    path.parent.mkdir(parents=True,exist_ok=True);pdf=pymupdf.open()
    for n in range(pages):page=pdf.new_page();page.insert_text((50,50),'SYNTHETIC TEXT PAGE '+str(n))
    pdf.save(path);pdf.close()


def test_recursive_inventory_includes_all_pdf_pages_and_corrupt_file(tmp_path):
    make_pdf(tmp_path/'nested'/'center'/'A.PDF',2);make_pdf(tmp_path/'other'/'b.pdf',1)
    (tmp_path/'bad.pdf').write_bytes(b'not a PDF');(tmp_path/'other'/'ignore.txt').write_text('ignored')
    result=scan(tmp_path)
    assert result['complete'] and result['pdf_count']==3 and result['page_count']==3
    assert len(result['files'])==3 and sum(r['status']=='failed' for r in result['files'])==1
    good=next(r for r in result['files'] if r['relative_path'].endswith('A.PDF'))
    assert good['cost_center']=='center' and len(good['page_types'])==2 and len(good['sha256'])==64


def test_unreadable_directory_is_not_reported_complete(tmp_path,monkeypatch):
    def broken(root,followlinks,onerror):
        onerror(PermissionError(13,'permission denied',str(tmp_path/'locked')))
        return iter(())
    monkeypatch.setattr('quickdice.batch_manifest.os.walk',broken)
    result=scan(tmp_path)
    assert not result['complete'] and result['directory_errors'][0]['error']=='PermissionError'


def test_cache_reuse_is_bound_to_company_source_pages_and_model_signature(tmp_path):
    pdf=tmp_path/'source.pdf';make_pdf(pdf,2);sha=hashlib.sha256(pdf.read_bytes()).hexdigest()
    row=dict(source=str(pdf),sha256=sha,pages=2);result=tmp_path/'invoice-faithful.json'
    images=[tmp_path/'p1.png',tmp_path/'p2.png']
    for image in images:image.write_bytes(b'UNIT IMAGE')
    result.write_text(json.dumps(dict(source_pdf=str(pdf),company_id='A',sha256=sha,pages=[dict(image=str(p)) for p in images])),encoding='utf-8')
    for page in (1,2):(tmp_path/f'page-{page}-model-v1.json').write_text('{}',encoding='utf-8')
    assert reusable_result(result,row,'A','model-v1') is not None
    assert reusable_result(result,row,'B','model-v1') is None
    assert reusable_result(result,row,'A','different-model') is None
    assert reusable_result(result,dict(row,pages=1),'A','model-v1') is None
    images[0].unlink();assert reusable_result(result,row,'A','model-v1') is None
    pdf.write_bytes(b'changed')
    assert reusable_result(result,row,'A','model-v1') is None


def test_corrupt_cached_json_does_not_stop_other_candidates(tmp_path):
    pdf=tmp_path/'a.pdf';make_pdf(pdf,1);result=tmp_path/'bad.json';result.write_text('{',encoding='utf-8')
    row=dict(source=str(pdf),sha256=hashlib.sha256(pdf.read_bytes()).hexdigest(),pages=1)
    assert reusable_result(result,row,'A','v1') is None

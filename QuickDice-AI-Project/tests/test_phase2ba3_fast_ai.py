import hashlib,json
import pymupdf,pytest
from quickdice.fast_ai import prepare_input,validate_response,cache_identity,NESTED,ITEM_KEYS,TOP


@pytest.fixture
def sample(tmp_path):
    root=tmp_path/'in';root.mkdir();pdf=root/'sample.pdf';doc=pymupdf.open();doc.new_page();doc.new_page();doc.save(pdf);doc.close()
    return dict(pdf=pdf,root=root,company='A',expected_company='A',expected_sha=hashlib.sha256(pdf.read_bytes()).hexdigest(),provider='gemini',model='synthetic-model',capabilities={'native_pdf':True,'image':True},authorized=True,prompt='SYNTHETIC PROMPT',output_limit=1000)


def test_native_pdf_and_complete_page_image_fallback(sample):
    native=prepare_input(**sample);assert native['mode']=='native_pdf' and native['pages']==[1,2]
    assert native['body']['contents'][0]['parts'][1]['inlineData']['mimeType']=='application/pdf'
    args=dict(sample,provider='deepseek',capabilities={'native_pdf':False,'image':True})
    images=prepare_input(**args);assert images['mode']=='page_images' and images['pages']==[1,2]
    assert sum('inlineData' in part for part in images['body']['contents'][0]['parts'])==2


def test_authorization_model_and_hash_fail_closed(sample):
    for change in ({'authorized':False},{'expected_company':'B'},{'expected_sha':'0'*64},{'capabilities':{}}):
        with pytest.raises(ValueError):prepare_input(**dict(sample,**change))


def test_prompt_and_model_version_are_cache_identity(sample):
    a=cache_identity('A',sample['expected_sha'],'gemini','m','prompt','rule-v1')
    assert a!=cache_identity('A',sample['expected_sha'],'gemini','m','prompt2','rule-v1')
    assert a!=cache_identity('A',sample['expected_sha'],'gemini','m2','prompt','rule-v1')
    assert a!=cache_identity('B',sample['expected_sha'],'gemini','m','prompt','rule-v1')


def test_json_validation_preserves_original_strings_and_rejects_placeholders():
    obj={k:{name:None for name in keys} for k,keys in NESTED.items()}
    item={k:None for k in ITEM_KEYS};item.update(code='00-ABC',quantity='2.00',unit_price='1.234',excel_uom=1,source_page=1,original_description='原文',english_description='translated')
    obj.update(stock_group_suggestion=None,items=[item],discounts=[],filename_suggestion=None,extraction_warnings=[])
    assert set(obj)==set(TOP) and validate_response(obj,1)['items'][0]['code']=='00-ABC'
    item['quantity']='unknown'
    with pytest.raises(ValueError):validate_response(obj,1)
    item['quantity']='2.00';item['source_page']=2
    with pytest.raises(ValueError):validate_response(obj,1)
    item['source_page']=1;item['excel_uom']=True
    with pytest.raises(ValueError):validate_response(obj,1)

from copy import deepcopy
from quickdice.fast_refinement import refine

def test_targeted_unit_never_replaces_valid_printed_price():
    first={'items':[dict(source_page=1,source_row_no='1',code='P-2',original_description='6200-2Z',english_description='6200-2Z',quantity='40',unit_price='2.00',original_uom=None,unit=None)]}
    second=deepcopy(first);second['items'][0].update(unit_price='6200-2Z',unit='PCS',unit_source='inferred',unit_reason='Bearing sold as individual items')
    before=deepcopy(first);result,changes=refine(first,second)
    assert result['items'][0]['unit_price']=='2.00' and result['items'][0]['unit']=='PCS'
    assert first==before and all(c['field']!='unit_price' for c in changes)

def test_unrelated_rows_never_refine_by_index():
    first={'items':[dict(source_page=1,source_row_no='1',code='A',original_description='bearing',quantity='2',unit_price='9')]}
    other={'items':[dict(source_page=2,source_row_no='1',code='B',original_description='bearing',unit='PCS',unit_source='inferred',unit_reason='individual')]}
    result,changes=refine(first,other)
    assert result==first and not changes

def test_translation_target_preserves_code_numbers_and_original():
    original={'items':[dict(source_page=1,source_row_no='1',code='000-A',original_description='آلة 20-AB',english_description='آلة 20-AB',quantity='3',unit_price='1.23450')]}
    reread=deepcopy(original);reread['items'][0].update(english_description='Machine 20-AB',unit_price='99',quantity='30')
    result,changes=refine(original,reread)
    assert result['items'][0]['english_description']=='Machine 20-AB'
    assert result['items'][0]['unit_price']=='1.23450' and result['items'][0]['quantity']=='3'
    assert original['items'][0]['english_description']=='آلة 20-AB'

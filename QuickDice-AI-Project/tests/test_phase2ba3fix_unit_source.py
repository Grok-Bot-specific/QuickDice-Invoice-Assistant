from quickdice.fast_draft import _expected

def test_suggested_unit_is_not_used_without_original_unit():
    candidate={'items':[{'item_code':{'value':'A-1'},'description':{'value':'ITEM'},'quantity':{'value':'1'},'unit_price':{'value':'2'},'uom':{'value':None},'unit':{'value':'PCS'}}]}
    warnings=[];rows,_=_expected(candidate,warnings,False)
    assert rows[0][3]==1 and rows[0][9] is None
    assert any('票面英文 Unit 未确定' in warning for warning in warnings)

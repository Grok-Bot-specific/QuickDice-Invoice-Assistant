from copy import deepcopy
from quickdice.fast_recheck import compare

def cell(value,page=1,evidence=False):
    return {'value':value,'page':page,'evidence':[{'page':page,'box':[.1,.1,.2,.2]}] if evidence else []}

def test_readonly_format_comparison_and_tax_conflict():
    base={'item_code':cell('SKU-A',evidence=True),'description':cell('ITEM',evidence=True),'quantity':cell('2',evidence=True),'unit_price':cell('5.00',evidence=True),'uom':cell('EA',evidence=True),'line_amount':cell('10.00',evidence=True)}
    local={'company_id':'A','sha256':'sha','items':[base],'fields':{'invoice_total':cell('1,000.00')}}
    other={k:cell(v['value']) for k,v in base.items()};candidate={'company_id':'A','sha256':'sha','items':[other]}
    payload={'invoice_info':{},'totals':{'invoice_total':'1000.00'},'items':[{'code':'SKU-A','original_description':'ITEM','quantity':'2','unit_price':'5.00','original_uom':'EA','line_amount':'11.50'}]}
    before=deepcopy((payload,local,candidate));result=compare(payload,local,candidate)
    assert next(x for x in result['header'] if x['field']=='invoice_total')['status']=='format_equal'
    amount=next(x for x in result['line_comparison'] if x['field']=='line_amount')
    assert amount['status']=='conflict' and '税前' in amount['note']
    assert (payload,local,candidate)==before and not result['automatic_overwrite']

def test_unmatched_rows_are_never_joined_by_count():
    local={'company_id':'A','sha256':'sha','items':[{'description':cell('ONE')}],'fields':{}}
    candidate={'company_id':'A','sha256':'sha','items':[{'description':cell('ONE')}]}
    result=compare({'invoice_info':{},'totals':{},'items':[{'original_description':'ONE'}]},local,candidate)
    assert result['unassociated_ai_rows']==[1] and result['candidate_links']==0

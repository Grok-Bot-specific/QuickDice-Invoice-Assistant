from copy import deepcopy
from quickdice.ui.compare_candidates import comparison_value,match_rows,rows
from quickdice.ocr.schema import BASIC_FIELDS
import pytest


def cell(value,page=1,located=False):
    return {'value':value,'page':page,'evidence':[{'page':page,'box':[.1,.1,.2,.2]}] if located else []}


def item(code,desc,qty,price,page,located=False):
    return {k:cell(v,page,located) for k,v in dict(item_code=code,description=desc,quantity=qty,unit_price=price,serial_no=None).items()}


def test_normalization_is_read_only_and_dates_are_unambiguous():
    assert comparison_value('149447.05','invoice_total')==comparison_value('149,447.05','invoice_total')
    assert comparison_value('2026-10-04','invoice_date')==comparison_value('04-Oct-2026','invoice_date')
    assert comparison_value('04/10/2026','invoice_date')!=comparison_value('2026-10-04','invoice_date')
    assert comparison_value('12,34','invoice_total')!=comparison_value('1234','invoice_total')


def test_synthetic_cross_page_never_assumes_order_or_merges_duplicate_code():
    # Both pages deliberately contain the same SKU; repeated rows on one page stay ambiguous.
    local=[item('SKU-X','long description begins',2,5,1,True),item('SKU-X','second page product',1,3,2,True),item('DUP','same',1,1,2,True),item('DUP','same',1,1,2,True),item('SKU-Y','new line',1,7,2,True)]
    remote=[item('DUP','same',1,1,2),item('SKU-X','second page product',1,3,2),item('SKU-X','description continued on page 2',2,5,2),item('SKU-X','long description begins',2,5,1),item('SKU-Y','new line',1,7,2)]
    matches=match_rows(local,remote)
    assert matches[0][0]==3 and matches[4][0]==4 and 1 not in matches
    assert 2 not in matches and 3 not in matches and 2 not in [v[0] for v in matches.values()]


def test_conflict_and_original_candidates_unchanged():
    fields={k:cell(None) for k in BASIC_FIELDS};fields['supplier_name']=cell('Seller A',1,True)
    document={'company_id':'A','sha256':'hash','fields':fields,'items':[]}
    p={'company_id':'A','sha256':'hash','fields':deepcopy(fields),'items':[]};p['fields']['supplier_name']=cell('Brand B')
    before=deepcopy((document,p));result=rows(document,{'gemini':p,'deepseek':deepcopy(p)},{});supplier=next(r for r in result if r['label']=='supplier_name')
    assert supplier['category']=='conflict' and supplier['human']=='未逐项确认'
    assert (document,p)==before
    p['company_id']='B'
    with pytest.raises(ValueError):rows(document,{'gemini':p},{})

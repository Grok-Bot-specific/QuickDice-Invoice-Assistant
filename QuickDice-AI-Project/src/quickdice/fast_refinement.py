"""Bounded targeted enrichment; a later response cannot rewrite valid prices."""
from copy import deepcopy
from decimal import Decimal,InvalidOperation
from .fast_policy import english_text

def numeric(value):
    try:return value is not None and Decimal(str(value).replace(',','')).is_finite()
    except InvalidOperation:return False

def refine(original,revised):
    result=deepcopy(original);changes=[]
    for i,row in enumerate(result['items'],1):
        # Evidence-bearing page + printed serial, supported by code or description.
        matches=[x for x in revised.get('items',[]) if row.get('source_row_no') is not None
                 and x.get('source_row_no')==row.get('source_row_no') and x.get('source_page')==row.get('source_page')
                 and ((row.get('code') and x.get('code')==row.get('code')) or x.get('original_description')==row.get('original_description'))]
        if len(matches)!=1:continue
        other=matches[0]
        def adopt(key):
            if row.get(key)!=other.get(key):
                changes.append(dict(row=i,field=key,original=row.get(key),value=other.get(key),source='targeted_visual_recheck'))
                row[key]=deepcopy(other.get(key))
        if (not row.get('english_description') or not english_text(row['english_description'])) and other.get('english_description') and english_text(other['english_description']):adopt('english_description')
        if not row.get('original_uom') and not row.get('unit'):
            if other.get('unit_source')=='inferred' and other.get('unit_reason') and other.get('unit'):
                for key in ('unit','unit_source','unit_reason'):adopt(key)
            elif other.get('original_uom'):
                for key in ('original_uom','unit','unit_source','unit_reason'):adopt(key)
        if row.get('code_status') in ('unknown','unreadable') and other.get('code_status')=='printed' and other.get('code') and other.get('code_evidence'):
            for key in ('code','code_status','code_evidence'):adopt(key)
        for key in ('quantity','unit_price'):
            if not numeric(row.get(key)) and numeric(other.get(key)):adopt(key)
    return result,changes

from decimal import Decimal
from pathlib import Path
from openpyxl import Workbook,load_workbook
from quickdice.domain import InvoiceItem
from quickdice.excel import HEADERS,export_items,inspect_template
from quickdice.vision.schema import output_schema
import pytest

def test_contract_is_seventeen_headers_and_sixteen_tabs():
    assert len(HEADERS)==17 and '\t'.join(HEADERS).count('\t')==16
    assert HEADERS==('SlNo','Code','Description','UoM','Unit Price','Plan No','Make/Manufacturer','Delivery Period','Remarks','Unit','Size','PartNo','Brand','Color','Dimension','Thickness','Qty \nRequested')
    assert 'arabic_description' not in output_schema()['properties']['items']['items']['properties']

def test_legacy_extra_header_does_not_leak_and_values_are_exact(tmp_path):
    template=tmp_path/'original.xlsx';book=Workbook();s=book.active
    s.append([*HEADERS,'Arabic Description']);s.append([1,'DEMO','TEMPLATE EXAMPLE']);book.save(template);book.close()
    assert inspect_template(template)['headers']==list(HEADERS)
    output=tmp_path/'result.xlsx';items=[InvoiceItem('MODEL-55', 'EA',Decimal('12.3456'),'PCS',Decimal('2.00'),code='00-A-01'),InvoiceItem('OTHER','EA',Decimal('3.40'),'PCS',Decimal('1'),code='B-2')]
    export_items(output,items,template)
    book=load_workbook(output);s=book.active
    assert (s.max_row,s.max_column)==(3,17) and [c.value for c in s[1]]==list(HEADERS)
    assert s['B2'].value=='00-A-01' and s['D2'].value==1 and type(s['D2'].value) is int
    assert s['E2'].value==12.3456 and s['E2'].number_format=='0.0000' and s['J2'].value=='PCS' and s['Q2'].value==2
    assert all(s.cell(r,c).value is None for r in (2,3) for c in (6,7,8,9,11,12,13,14,15,16))
    assert 'TEMPLATE EXAMPLE' not in str([[c.value for c in row] for row in s.iter_rows()]);book.close()

def test_non_english_description_or_unit_is_not_exported(tmp_path):
    for item in (InvoiceItem('خدمة',1,Decimal('1'),'EA',Decimal('1')),InvoiceItem('ITEM',1,Decimal('1'),'قطعة',Decimal('1'))):
        with pytest.raises(ValueError):export_items(tmp_path/'blocked.xlsx',[item])
    assert not (tmp_path/'blocked.xlsx').exists()

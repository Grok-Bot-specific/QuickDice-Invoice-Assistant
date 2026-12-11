from decimal import Decimal
from openpyxl import load_workbook
import pytest
from quickdice.domain import InvoiceItem
from quickdice.excel import export_items,validate_export


def test_synthetic_excel_keeps_decimal_display_and_formula_text(tmp_path):
    path=tmp_path/'synthetic.xlsx'
    items=[InvoiceItem('=SYNTHETIC','EA',Decimal('0.125'),'EA',Decimal('2.500'),code='=0001')]
    export_items(path,items,data_origin='synthetic')
    book=load_workbook(path,data_only=False);sheet=book.active
    assert sheet['B2'].value=='=0001' and sheet['B2'].data_type=='s'
    assert sheet['C2'].value=='=SYNTHETIC' and sheet['C2'].data_type=='s'
    assert Decimal(str(sheet['E2'].value))==Decimal('0.125') and sheet['E2'].number_format=='0.000'
    assert Decimal(str(sheet['Q2'].value))==Decimal('2.500') and sheet['Q2'].number_format=='0.000'
    book.close()


def test_unrepresentable_number_never_creates_a_file(tmp_path):
    path=tmp_path/'synthetic.xlsx'
    item=InvoiceItem('SYNTHETIC','EA',Decimal('1.0000000000000001'),'EA',Decimal('1'))
    with pytest.raises(ValueError,match='无损'):export_items(path,[item])
    assert not path.exists()


def test_reopen_detects_altered_value_even_when_shape_is_valid(tmp_path):
    path=tmp_path/'synthetic.xlsx';items=[InvoiceItem('SYNTHETIC','EA',Decimal('2.50'),'EA',Decimal('3'),code='001-A')]
    export_items(path,items,data_origin='synthetic')
    book=load_workbook(path);book.active['E2']=3.5;book.save(path);book.close()
    with pytest.raises(ValueError,match='单价'):validate_export(path,1,items)

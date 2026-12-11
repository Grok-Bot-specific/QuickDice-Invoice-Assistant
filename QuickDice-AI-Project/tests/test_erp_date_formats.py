from datetime import date

from quickdice.erp.adapter import PywinautoErpAdapter
from quickdice.erp.selectors import ErpSelectors


def test_quickdice_date_layouts_are_split_between_voucher_and_due_dates():
    selectors = ErpSelectors()
    adapter = PywinautoErpAdapter(selectors)
    value = date(2026, 11, 13)
    assert adapter._date(value, selectors.date_format_numeric) == "13-11-2026"
    assert adapter._date(value, selectors.date_format_english) == "13-Nov-2026"
    assert selectors.date_format_numeric == "%d-%m-%Y"
    assert selectors.date_format_english == "%d-%b-%Y"

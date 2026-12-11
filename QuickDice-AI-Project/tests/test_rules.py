from datetime import date
from decimal import Decimal
import pytest

from quickdice.domain import CompanyConfig, InvoiceItem, Period, StockRule, apply_dates, increment_code
from quickdice.errors import ErrorCode, RecoveryRule, classify_error


@pytest.mark.parametrize("original,target,expected", [
    ("2026-09-30", "2026-10", "2026-10-01"),
    ("2026-10-04", "2026-10", "2026-10-04"),
    ("2025-10-31", "2026-10", "2026-10-01"),
    ("2026-12-31", "2027-01", "2027-01-01"),
    ("2024-02-29", "2024-03", "2024-03-01"),
    ("2026-11-01", "2026-10", "2026-10-01"),
])
def test_monthly_dates(original, target, expected):
    original = date.fromisoformat(original)
    result = apply_dates(original, Period.MONTHLY, target)
    assert result.voucher_date == result.supply_date == date.fromisoformat(expected)
    assert result.invoice_date == result.effective_date == result.due_date == original


@pytest.mark.parametrize("period", list(Period)[1:])
def test_other_periods_keep_every_date(period):
    original = date(2025, 12, 31)
    result = apply_dates(original, period, "2026-10")
    assert set(result.to_dict().values()) == {original.isoformat()}


@pytest.mark.parametrize("target", ["2026-13", "2026-00", "2026-1", "abc", "0000-01"])
def test_invalid_month_rejected(target):
    with pytest.raises(ValueError):
        apply_dates(date(2026, 1, 1), "月报", target)


def test_custom_dates_cannot_silently_apply():
    with pytest.raises(ValueError, match="尚未实现"):
        CompanyConfig(custom_date_rules={"voucher": "override"}).validate()


@pytest.mark.parametrize("start,offset,expected", [("0001", 1, "0002"), ("GS0099", 1, "GS0100"), ("GS99", 1, "GS100"), ("A_001", 0, "A_001")])
def test_code_format(start, offset, expected):
    assert increment_code(start, offset) == expected


@pytest.mark.parametrize("rule", [StockRule(""), StockRule("Goods", False), StockRule("Goods", False, "Goods", "1"), StockRule("Goods", False, "Material", "ABC")])
def test_bad_stock_rule(rule):
    with pytest.raises(ValueError):
        rule.validate()


@pytest.mark.parametrize("code", [ErrorCode.SAVE_UNCLEAR, ErrorCode.DUPLICATE_INVOICE, ErrorCode.UNKNOWN])
def test_uncertain_errors_never_auto_retry(code):
    with pytest.raises(ValueError):
        RecoveryRule(code, "retry_simulated", 1).validate()


@pytest.mark.parametrize("message,code", [("SQL Server unavailable", ErrorCode.SQL_CONNECTION), ("Excel SlNo not integer", ErrorCode.EXCEL_SLNO), ("Item Code changed", ErrorCode.ITEM_CODE_CHANGED), ("unrecognized", ErrorCode.UNKNOWN)])
def test_classification(message, code):
    assert classify_error(message) == code


@pytest.mark.parametrize("price,qty", [("NaN", "1"), ("1", "Infinity"), ("-1", "1"), ("1", "0")])
def test_invalid_item_numbers(price, qty):
    with pytest.raises(ValueError):
        InvoiceItem("Product", 1, Decimal(price), "Unit", Decimal(qty)).validate()

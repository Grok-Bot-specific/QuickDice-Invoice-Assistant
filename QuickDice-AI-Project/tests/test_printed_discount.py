"""R-124：票面印了整单折扣、税前已是折后金额时，按折扣票把差额摊进各行单价（2026-12-08 票 70）。"""
from decimal import Decimal

from quickdice.erp.entrydata import _discount_total, printed_discount_note, reconcile_amounts

# 票 70 实测票面：11 行工时 × 时薪，合计 269298.25，折扣 700，税前 268598.25
LINES_70 = [{"quantity": q, "unit_price": p} for q, p in (
    ("2431.5", "12.5"), ("1462", "14"), ("250", "20"), ("637.5", "18"), ("273", "15"), ("3105", "12.5"),
    ("283", "22"), ("305.5", "18"), ("337", "12"), ("5303.5", "12.5"), ("7332.5", "10.5"))]


def test_discount_total_sums_printed_discounts():
    assert _discount_total([{"amount": "700", "description": "Discount"}]) == "700"
    assert _discount_total([{"amount": "-50.5"}, {"amount": None}]) == "50.5"
    assert _discount_total([]) == "" and _discount_total(None) == ""


def test_ticket_70_discount_spread_into_unit_prices():
    note = printed_discount_note(LINES_70, "268598.25", "700")
    assert "R-124" in note
    lines, msg = reconcile_amounts(LINES_70, "268598.25", adjust_large=bool(note))
    # R-125：ERP 单价只存 4 位，每行都不能超过 4 位，合计仍要落在票面半分以内
    assert all(-Decimal(l["unit_price"]).as_tuple().exponent <= 4 for l in lines)
    total = sum(Decimal(l["quantity"]) * Decimal(l["unit_price"]) for l in lines)
    assert abs(total - Decimal("268598.25")) <= Decimal("0.005") and "差额较大" in msg


def test_gap_not_equal_to_discount_is_left_alone():
    assert printed_discount_note(LINES_70, "268000", "700") == ""      # 差 1298.25，不是 700
    assert printed_discount_note(LINES_70, "268598.25", "") == ""      # 票面没印折扣

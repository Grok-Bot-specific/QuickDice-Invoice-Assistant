"""ZATCA 二维码 VAT 纠偏与折扣票折后净额闭合的单元测试。"""
from __future__ import annotations

from quickdice.erp.entrydata import (
    amount_identity_issue,
    reconcile_discount_net,
    resolve_vat_with_qr,
)


def test_resolve_vat_with_qr_fixes_14_digit_vat():
    qr = {"status": "ok", "fields": {"seller_vat": "305564544900003"}}
    vat, note = resolve_vat_with_qr("30556454900003", qr, company_vat="377830977100003")
    assert vat == "305564544900003"
    assert "30556454900003 → 305564544900003" in note


def test_resolve_vat_with_qr_preserves_valid_15_digit_vat_r50():
    # R-50：识别值本身是合法 15 位（首尾为 3）时，绝不用二维码覆盖
    qr = {"status": "ok", "fields": {"seller_vat": "300489594300003"}}
    vat, note = resolve_vat_with_qr("300489259430003", qr, company_vat="377830977100003")
    assert vat == "300489259430003"
    assert note == ""


def test_resolve_vat_with_qr_rejects_company_vat_or_unrelated_qr():
    qr_ours = {"status": "ok", "fields": {"seller_vat": "377830977100003"}}
    vat, note = resolve_vat_with_qr("37783097710003", qr_ours, company_vat="377830977100003")
    assert vat == "37783097710003"
    assert note == ""

    qr_far = {"status": "ok", "fields": {"seller_vat": "344444444400003"}}
    vat2, note2 = resolve_vat_with_qr("30556454900003", qr_far, company_vat="377830977100003")
    assert vat2 == "30556454900003"
    assert note2 == ""


def test_reconcile_discount_net_closes_15_percent_discount_invoices():
    cases = [
        ("1179.00", "153.90", "1179.90", "1026.00"),
        ("1830.00", "247.05", "1894.05", "1647.00"),
        ("9150.00", "1166.63", "8944.13", "7777.50"),
        ("20.00", "2.61", "20.01", "17.40"),
        ("75511.39", "9892.22", "75840.41", "65948.19"),
    ]
    for net, vat, total, expected in cases:
        payload = {"amount_before_tax": net, "vat_amount": vat, "invoice_total": total}
        note = reconcile_discount_net(payload)
        assert note != ""
        assert payload["amount_before_tax"] == expected
        assert amount_identity_issue(payload["amount_before_tax"], vat, total) == ""


def test_reconcile_discount_net_ignores_non_15_percent_mismatch():
    payload = {"amount_before_tax": "1000.00", "vat_amount": "50.00", "invoice_total": "900.00"}
    note = reconcile_discount_net(payload)
    assert note == ""
    assert payload["amount_before_tax"] == "1000.00"

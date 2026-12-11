"""R-50 补充（用户 2026-12-07 定）：二维码 VAT 与台账一致时，可以纠正模型读错的 15 位 VAT。
实测 1124-1130：JAWAHER TAIBA 等 14 张，DeepSeek 读错一两位，二维码 375221982700003 与台账 L05850 一致。"""
from quickdice.erp.entrydata import resolve_vat_with_qr

QR = {"status": "ok", "fields": {"seller_vat": "375221982700003"}}
OURS = "377830977100003"


def test_valid_15_digit_misread_fixed_when_qr_in_ledger():
    vat, note = resolve_vat_with_qr("375221988200003", QR, company_vat=OURS,
                                    ledger_vats={"375221982700003"})
    assert vat == "375221982700003"
    assert "二维码与台账一致" in note


def test_not_fixed_when_qr_not_in_ledger():
    # 2079363R 实测：供应商二维码自己会写错，不在台账里就不信
    vat, note = resolve_vat_with_qr("375221988200003", QR, company_vat=OURS, ledger_vats={"300000000000003"})
    assert vat == "375221988200003" and note == ""


def test_not_fixed_when_qr_is_another_company():
    far = {"status": "ok", "fields": {"seller_vat": "344444444444443"}}
    vat, note = resolve_vat_with_qr("375221988200003", far, company_vat=OURS, ledger_vats={"344444444444443"})
    assert vat == "375221988200003" and note == ""


def test_same_vat_untouched():
    vat, note = resolve_vat_with_qr("375221982700003", QR, company_vat=OURS, ledger_vats={"375221982700003"})
    assert vat == "375221982700003" and note == ""

"""R-123：新建供应商前查 VAT 只差 1~2 位的老供应商（2026-12-08 用户要求新建一定要严格）。

案例取自 1124-1130 批：DeepSeek 读错 VAT，新建了 L02334 / L02397 / L02332 三个重复档案。
"""
from quickdice.erp.entrydata import _edit_distance, near_vat_supplier_gate
from quickdice.references import ReferenceRecord

LEDGER = [
    ReferenceRecord("L07527", "ROWAD AL MADAR MAINTENANCE CO.", "377257951900003", "شركة رواد المدار للصيانة"),
    ReferenceRecord("L05995", "HYDRULIC SUPPLIES(COMPANY AL RUMMANAT AL ALAMIYYAH FOR TRADING)", "377962193600003",
                    "شركة الإمداد الهيدروليكي (شركة الرمانات العالمية للتجارة)"),
    ReferenceRecord("L05573", "ZAHID NAWAB TRADING COMPANY", "377599616400003", "شركة زاهد نواب التجارية"),
    ReferenceRecord("L07802", "GOLDEN TIRE COMPANY", "370480080400003", "شركة جولدن تاير"),
    ReferenceRecord("L07629", "ZTRUST", "300649142800003", ""),
]


def test_edit_distance_counts_swap_as_two_at_most():
    assert _edit_distance("377599161400003", "377599616400003") == 2
    assert _edit_distance("377258951900003", "377257951900003") == 1


def test_misread_vat_uses_old_supplier():
    cases = [
        ("377258951900003", ["Rowad Al Madar Maintenance Company", "شركة رواد المدار للصيانة"], "L07527"),
        ("377662193600003", ["Company Al Rummanat Al Alamiyah For Trading", "شركة الرمانات العالمية للتجارة"], "L05995"),
        ("377599161400003", ["Al Hadaf Bawab Trading Company", "شركة الهدف بواب التجارية"], "L05573"),
    ]
    for vat, names, code in cases:
        action, got, text = near_vat_supplier_gate(vat, names, LEDGER)
        assert (action, got) == ("use", code) and "R-123" in text


def test_same_trade_word_is_not_same_company():
    # 差 2 位、只是同行（轮胎）→ 不套老代码，也不拦，照常新建
    assert near_vat_supplier_gate("370480980300003", ["MODERN CENTER FOR TIRES", "مركز حديث للإطارات"], LEDGER)[0] == ""


def test_one_digit_off_and_unlike_name_blocks_unless_qr_confirms():
    names = ["AL-MUQBAL ELECTRONIC DEVICES"]
    assert near_vat_supplier_gate("300549142800003", names, LEDGER)[0] == "block"
    assert near_vat_supplier_gate("300549142800003", names, LEDGER, qr_vat="300549142800003")[0] == ""


def test_far_or_bad_vat_is_left_alone():
    assert near_vat_supplier_gate("300000000000003", ["Anyone"], LEDGER) == ("", "", "")
    assert near_vat_supplier_gate("31132152850000", ["Rowad"], LEDGER) == ("", "", "")   # 14 位交给 vat_format 拦

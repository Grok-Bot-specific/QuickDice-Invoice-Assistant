"""R-128：票面编码 ERP 用不了（带 # / 空格、同票重复）就清空，交给自动发号（2026-12-08 SI-004 / 0001-4 实测）。"""
from quickdice.erp.entrydata import drop_unusable_codes


def test_hash_and_space_codes_cleared():
    lines = [{"code": "AFC #004"}, {"code": "AFC #003"}, {"code": "040351"}]
    note = drop_unusable_codes(lines)
    assert [l["code"] for l in lines] == ["", "", "040351"] and "R-128" in note


def test_duplicate_codes_in_one_ticket_cleared():
    lines = [{"code": "0001"}, {"code": "0001"}, {"code": "MTRL-06505"}]
    drop_unusable_codes(lines)
    assert [l["code"] for l in lines] == ["", "", "MTRL-06505"]


def test_normal_codes_untouched():
    lines = [{"code": "SERV-02649"}, {"code": "HW5296OSCWD25K"}, {"code": ""}, {"code": "043-999"}]
    assert drop_unusable_codes(lines) == "" and lines[0]["code"] == "SERV-02649"

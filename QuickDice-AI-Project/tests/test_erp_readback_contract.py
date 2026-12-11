"""读回契约：read_back 产出的键必须覆盖 verify_header 的硬校验要求。

真机曾因 adapter 输出 ``supplier``、service 要求 ``supplier_name`` 而必然 PAUSED，
假件用了另一个键名把这套缺陷完全掩盖。这组测试永久锁住两边的一致性。
"""
from __future__ import annotations

from quickdice.erp.adapter import HEADER_FIELDS
from quickdice.erp.models import ErpReadback
from quickdice.erp.service import REQUIRED_HEADER_FIELDS, verify_header
from erp_fakes import FakeErpAdapter, make_payload


def test_required_fields_are_all_produced_by_adapter():
    missing = set(REQUIRED_HEADER_FIELDS) - set(HEADER_FIELDS)
    assert missing == set(), f"verify_header 要求但 adapter 不产出的键：{sorted(missing)}"


def test_fake_readback_covers_every_required_field(tmp_path, company):
    payload = make_payload(tmp_path, company_id=company)
    fake = FakeErpAdapter()
    fake.fill_header(payload)
    header = fake.read_back().header
    assert [key for key in REQUIRED_HEADER_FIELDS if key not in header] == []
    assert verify_header(payload, fake.read_back()) == []


def test_missing_supplier_account_blocks(tmp_path, company):
    payload = make_payload(tmp_path, company_id=company)
    fake = FakeErpAdapter()
    fake.fill_header(payload)
    broken = dict(fake.read_back().header)
    broken.pop("supplier_account")
    issues = verify_header(payload, ErpReadback(header=broken))
    assert [issue.field for issue in issues] == ["supplier_account"]
    assert issues[0].severity == "error"


def test_supplier_name_mismatch_is_warning_only(tmp_path, company):
    payload = make_payload(tmp_path, company_id=company)
    fake = FakeErpAdapter()
    fake.fill_header(payload)
    header = dict(fake.read_back().header)
    header["supplier_name"] = "ACME SUPPLIER COMPANY"
    issues = verify_header(payload, ErpReadback(header=header))
    assert [issue.severity for issue in issues] == ["warning"]
    assert [issue for issue in issues if issue.severity == "error"] == []


def test_supplier_name_punctuation_only_difference_is_silent(tmp_path, company):
    payload = make_payload(tmp_path, company_id=company)
    fake = FakeErpAdapter()
    fake.fill_header(payload)
    header = dict(fake.read_back().header)
    header["supplier_name"] = "  acme   supplier.  "
    assert verify_header(payload, ErpReadback(header=header)) == []


def test_wrong_supplier_account_value_blocks(tmp_path, company):
    payload = make_payload(tmp_path, company_id=company)
    fake = FakeErpAdapter()
    fake.fill_header(payload)
    header = dict(fake.read_back().header)
    header["supplier_account"] = "SUP-999"
    issues = verify_header(payload, ErpReadback(header=header))
    assert [issue.field for issue in issues] == ["supplier_account"]

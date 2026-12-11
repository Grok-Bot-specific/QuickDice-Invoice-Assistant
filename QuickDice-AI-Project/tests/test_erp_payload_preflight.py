from dataclasses import replace
from pathlib import Path

from quickdice.domain import CompanyConfig
from quickdice.erp.models import ErpIssue
from quickdice.erp.payload import parse_date
from quickdice.erp.preflight import check
from quickdice.erp.repository import ErpRepository
from erp_fakes import make_payload


def config_for(payload) -> CompanyConfig:
    return CompanyConfig(invoice_root=str(Path(payload.source_pdf).parent), target_month="2026-10")


def test_payload_matches_references_and_keeps_the_existing_dates(tmp_path):
    payload = make_payload(tmp_path)
    assert payload.supplier_account == "SUP-001"
    assert payload.purchase_account == "PUR-001"
    assert payload.cost_center == "CC-001"
    # supplier_candidates 是 11-18「新老供应商判定前移」新增的生成阶段字段，
    # 表示同一 VAT 在台账里命中多条时的候选列表，不属于匹配状态。
    matching = dict(payload.matching)
    matching.pop("supplier_candidates", None)
    assert matching == {"supplier": "exact", "purchase_account": "exact", "cost_center": "exact"}
    assert payload.voucher_date.isoformat() == "2026-10-04"
    assert payload.amount_before_tax == 100


def test_monthly_cross_month_moves_only_voucher_and_supply(tmp_path):
    payload = make_payload(tmp_path, invoice_date="2026-09-15")
    assert payload.voucher_date.isoformat() == "2026-10-01"
    assert payload.supply_date.isoformat() == "2026-10-01"
    assert payload.invoice_date.isoformat() == "2026-09-15"
    assert payload.effective_date.isoformat() == "2026-09-15"
    assert payload.due_date.isoformat() == "2026-09-15"


def test_parse_date_accepts_invoice_formats():
    assert parse_date("04-Oct-2026").isoformat() == "2026-10-04"
    assert parse_date("2026-10-04").isoformat() == "2026-10-04"


def test_preflight_clean_payload_has_no_issues(tmp_path, store):
    payload = make_payload(tmp_path)
    assert check(payload, config=config_for(payload), repo=ErpRepository(store)) == []


def test_missing_unit_is_inferred_to_pcs(tmp_path, store):
    payload = make_payload(tmp_path, code="", unit="", review=False)
    assert payload.lines[0].unit == "PCS"
    issues = check(payload, config=config_for(payload), repo=ErpRepository(store))
    fields = {issue.field for issue in issues}
    assert "code" in fields and "unit" not in fields


def test_stock_group_is_inferred_when_not_supplied(tmp_path):
    payload = make_payload(tmp_path, stock_group="", description="608.2RSC3")
    assert payload.lines[0].stock_group == "Equipments Spare Parts"


def test_normalized_match_ignores_spacing_differences():
    from quickdice.erp.payload import normalized_match
    from quickdice.references import ReferenceRecord

    records = [ReferenceRecord("Z-0014", "DURMA PP 12 EXPANSION CCGT IPP PROJECT")]
    match = normalized_match("DURMA PP12 EXPANSION CCGT IPP PROJECT", records)
    assert match is not None and match.matched and match.code == "Z-0014"


def test_normalized_match_stays_empty_when_ambiguous():
    from quickdice.erp.payload import normalized_match
    from quickdice.references import ReferenceRecord

    records = [
        ReferenceRecord("Z-1", "PROJECT A 1"),
        ReferenceRecord("Z-2", "PROJECTA1"),
    ]
    assert normalized_match("PROJECT A 1", records) is None


def test_default_purchase_account_applies_only_to_tangible_lines():
    from dataclasses import replace
    from decimal import Decimal

    from quickdice.erp.models import ErpLine
    from quickdice.erp.payload import default_purchase_account
    from quickdice.references import ReferenceBundle, ReferenceRecord

    references = ReferenceBundle(purchase_accounts=[ReferenceRecord("L00297", "Purchase of Materials")])
    line = ErpLine(row=1, description="608.2RSC3", code="SMS-8257", code_source="printed",
                   unit="PCS", quantity=Decimal("40"), unit_price=Decimal("2"),
                   stock_group="Equipments Spare Parts")
    assert default_purchase_account(references, [line]) == "L00297"
    assert default_purchase_account(references, [replace(line, stock_group="Services")]) == ""


def test_preflight_blocks_existing_verified_voucher(tmp_path, store):
    payload = make_payload(tmp_path)
    repo = ErpRepository(store)
    repo.record_voucher(payload.company_id, "V-001", payload.invoice_key(), payload.source_sha256)
    issues = check(payload, config=config_for(payload), repo=repo)
    assert any(issue.field == "duplicate" for issue in issues)


def test_invoice_key_is_stable_and_isolated_by_company(tmp_path):
    first = make_payload(tmp_path, company_id=1)
    second = replace(first, company_id=2)
    assert first.invoice_key() == second.invoice_key()
    assert first.invoice_key().startswith("370000000000003|")

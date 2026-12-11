from quickdice.domain import StockRule
from quickdice.erp.rules import apply_stock_rules
from erp_fakes import make_payload


def test_disabled_group_is_replaced_and_keeps_printed_code(tmp_path, store, company):
    store.save_stock_rules(company, [
        StockRule("Services", False, "Material", "SERV-0001"),
        StockRule("Material", True, "", ""),
    ])
    payload = make_payload(tmp_path, company_id=company, stock_group="Services", code="PRINTED-1")
    result = apply_stock_rules(store, payload)
    line = result.lines[0]
    assert line.stock_group == "Material"
    assert line.code == "PRINTED-1"
    assert line.code_source == "printed"


def test_disabled_group_generates_only_for_missing_codes(tmp_path, store, company):
    store.save_stock_rules(company, [
        StockRule("Services", False, "Material", "SERV-0001"),
        StockRule("Material", True, "", ""),
    ])
    payload = make_payload(tmp_path, company_id=company, stock_group="Services", code="")
    result = apply_stock_rules(store, payload)
    line = result.lines[0]
    assert line.stock_group == "Material"
    assert line.code == "SERV-0001"
    assert line.code_source == "generated"


def test_enabled_group_is_untouched(tmp_path, store, company):
    store.save_stock_rules(company, [
        StockRule("Material", True, "", ""),
    ])
    payload = make_payload(tmp_path, company_id=company, stock_group="Material", code="KEEP-1")
    result = apply_stock_rules(store, payload)
    assert result.lines[0].stock_group == "Material"
    assert result.lines[0].code == "KEEP-1"
    assert result.lines[0].code_source == "printed"

from quickdice.erp.stock_groups import KNOWN_STOCK_GROUPS, infer_stock_group


def test_known_groups_match_the_erp_list():
    assert KNOWN_STOCK_GROUPS == (
        "Goods", "Services", "Rental Services", "Technical Services",
        "Project Support Services", "Equipments Spare Parts", "Goods2", "Material",
    )


def test_bearing_code_selects_spare_parts():
    assert infer_stock_group("608.2RSC3", "SMS-8257", "PCS") == "Equipments Spare Parts"


def test_spare_part_keywords_select_spare_parts():
    assert infer_stock_group("Hydraulic hose 1/2", "", "") == "Equipments Spare Parts"
    assert infer_stock_group("Bearing kit", "", "") == "Equipments Spare Parts"


def test_service_and_rental_keywords():
    assert infer_stock_group("Crane rental for 3 days", "", "") == "Rental Services"
    assert infer_stock_group("Technical inspection", "", "") == "Technical Services"
    assert infer_stock_group("Site supervision", "", "") == "Project Support Services"
    assert infer_stock_group("Installation labour", "", "") == "Services"


def test_material_keywords():
    assert infer_stock_group("Cement 50 kg bag", "", "") == "Material"
    assert infer_stock_group("Steel rebar 12mm", "", "") == "Material"


def test_unknown_item_falls_back_to_goods():
    assert infer_stock_group("Laptop computer", "", "") == "Goods"

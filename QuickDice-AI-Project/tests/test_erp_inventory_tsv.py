from decimal import Decimal

import pytest

from quickdice.erp.inventory import (
    INVENTORY_COLUMNS,
    InventoryPasteError,
    build_inventory_tsv,
    item_lines,
    parse_inventory_tsv,
)
from quickdice.erp.models import ErpLine


def make_line(**overrides):
    values = dict(
        row=1,
        description="608.2RSC3",
        code="SMS-8257",
        code_source="printed",
        unit="PCS",
        quantity=Decimal("40"),
        unit_price=Decimal("2"),
        stock_group="Equipments Spare Parts",
        uom=1,
    )
    values.update(overrides)
    return ErpLine(**values)


def test_tsv_follows_template_column_order():
    text = build_inventory_tsv([make_line()])
    parsed = parse_inventory_tsv(text)
    assert parsed[0]["width"] == len(INVENTORY_COLUMNS) == 17
    assert parsed[0]["sl_no"] == "1"
    assert parsed[0]["code"] == "SMS-8257"
    assert parsed[0]["description"] == "608.2RSC3"
    assert parsed[0]["uom"] == "1"
    assert parsed[0]["unit_price"] == "2"
    assert parsed[0]["quantity"] == "40"


def test_tsv_numbers_rows_and_keeps_quantity_last():
    first = make_line(row=1)
    second = make_line(row=2, code="SMS-9000", description="630.2RSC3",
                       quantity=Decimal("5"), unit_price=Decimal("12.5"))
    rows = parse_inventory_tsv(build_inventory_tsv([first, second]))
    assert [row["sl_no"] for row in rows] == ["1", "2"]
    assert rows[1]["code"] == "SMS-9000"
    assert rows[1]["unit_price"] == "12.5"
    assert rows[1]["quantity"] == "5"


def test_mixed_stock_groups_are_rejected():
    with pytest.raises(InventoryPasteError):
        build_inventory_tsv([make_line(), make_line(row=2, stock_group="Goods")])


def test_text_uom_is_rejected():
    with pytest.raises(InventoryPasteError):
        build_inventory_tsv([make_line(uom="PCS")])


def test_zero_quantity_is_rejected():
    with pytest.raises(InventoryPasteError):
        build_inventory_tsv([make_line(quantity=Decimal("0"))])


def test_missing_code_is_rejected():
    with pytest.raises(InventoryPasteError):
        build_inventory_tsv([make_line(code="")])


def test_item_lines_reads_partially_visible_row():
    cells = [
        (0, 0, "1"),
        (0, 1, "SMS-8257"),
        (0, 2, "608.2RSC3"),
        (0, 3, "Fixed Rate"),
        (0, 4, "40"),
        (0, 5, "2.00"),
        (0, 6, "0"),
    ]
    lines = item_lines(cells)
    assert lines == [
        {"code": "SMS-8257", "description": "608.2RSC3", "quantity": "40", "unit_price": "2.00"}
    ]


def test_item_lines_keeps_rows_separate_when_columns_scroll():
    cells = [
        (0, 1, "SMS-8257"),
        (0, 4, "40"),
        (0, 5, "2.00"),
        (1, 1, "SMS-9000"),
        (1, 4, "5"),
        (1, 5, "12.5"),
    ]
    lines = item_lines(cells)
    assert [line["code"] for line in lines] == ["SMS-8257", "SMS-9000"]
    assert lines[1]["quantity"] == "5"

"""Inventory List to Upload clipboard contract, verified on 2026-11-14 against V-5.0.0.3934.

The ERP reads a tab separated clipboard payload with the column order of
`Excel-Template/QuickDice-Inventory-Template.xlsx` (sheet `Copy From This`).
`Qty Requested` is the last column and lands in the grid's Quantity cell;
short payloads shift price into Quantity or Plan No, so every row is padded.
"""
from __future__ import annotations

from decimal import Decimal

from .models import ErpLine

INVENTORY_COLUMNS = (
    "SlNo",
    "Code",
    "Description",
    "UoM",
    "Unit Price",
    "Plan No",
    "Manufacturer",
    "Delivery Period",
    "Remarks",
    "Unit",
    "Size",
    "PartNo",
    "Brand",
    "Color",
    "Dimension",
    "Thickness",
    "Qty Requested",
)

# Voucher item grid: #, Item Code, Description, UnitRateMethod, Qty,
# Unit Price, Discount, Amount, VAT Desc, VAT, Total.
ITEM_GRID_COLUMNS = 11
ITEM_FIELDS = {"code": 1, "description": 2, "quantity": 4, "unit_price": 5}


class InventoryPasteError(ValueError):
    """Raised when a line cannot be expressed in the ERP paste contract."""


def _number(value: Decimal) -> str:
    text = format(Decimal(value), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _uom(line: ErpLine) -> str:
    uom = line.uom
    if not isinstance(uom, int) or isinstance(uom, bool):
        raise InventoryPasteError(f"行 {line.row}: UoM 必须是整数编号，不能是 {uom!r}")
    if not 1 <= uom <= 255:
        raise InventoryPasteError(f"行 {line.row}: UoM 编号 {uom} 超出 Byte 范围")
    return str(uom)


def build_inventory_tsv(lines) -> str:
    """Return the clipboard text for one Inventory List to Upload paste."""
    rows = list(lines)
    if not rows:
        raise InventoryPasteError("没有可导入的商品行")
    groups = {line.stock_group for line in rows}
    if len(groups) > 1:
        raise InventoryPasteError(f"一次粘贴只能使用一个 Stock Group：{sorted(groups)}")
    out = []
    for index, line in enumerate(rows, start=1):
        if not line.code.strip():
            raise InventoryPasteError(f"行 {line.row}: 缺少 GS Code")
        if Decimal(line.quantity) <= 0:
            raise InventoryPasteError(f"行 {line.row}: 数量必须大于 0")
        cells = [
            str(index),
            line.code.strip(),
            line.description.strip(),
            _uom(line),
            _number(line.unit_price),
        ]
        cells.extend([""] * (len(INVENTORY_COLUMNS) - 6))
        cells.append(_number(line.quantity))
        out.append("\t".join(cells))
    return "\r\n".join(out)


def parse_inventory_tsv(text: str) -> list[dict]:
    """Read back a paste payload; used by tests and preflight evidence."""
    rows = []
    for raw in text.splitlines():
        if not raw.strip():
            continue
        cells = raw.split("\t")
        rows.append(
            {
                "sl_no": cells[0],
                "code": cells[1],
                "description": cells[2],
                "uom": cells[3],
                "unit_price": cells[4],
                "quantity": cells[16],
                "width": len(cells),
            }
        )
    return rows


def item_lines(cells) -> list[dict]:
    """Build voucher lines from (row, column, text) cells.

    Only the cells the grid actually renders are reported, so rows are rebuilt by
    their grid coordinates instead of by position in a flat list.
    """
    grid = {}
    for row, column, text in cells:
        grid[(row, column)] = str(text).strip()
    rows = sorted({row for row, _ in grid})
    return [
        {name: grid.get((row, column), "") for name, column in ITEM_FIELDS.items()}
        for row in rows
    ]

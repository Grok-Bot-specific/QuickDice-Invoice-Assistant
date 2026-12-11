"""QuickDice A:Q upload contract. Never copies template sample rows."""
from __future__ import annotations

from pathlib import Path
import os
import math
from decimal import Decimal
from dataclasses import replace
from uuid import uuid4

# openpyxl 首次导入约 3.5 秒，而这里只有「读模板 / 导 Excel / 校 Excel」才用到。
# UI 启动时只拿 HEADERS 常量，不该为它付这个钱（2026-11-22 实测）。
# ponytail: 三处函数内导入；如果哪天启动就要写 Excel，再挪回顶层。

from .domain import InvoiceItem
from .references import normalize


HEADERS = (
    "SlNo", "Code", "Description", "UoM", "Unit Price", "Plan No", "Make/Manufacturer",
    "Delivery Period", "Remarks", "Unit", "Size", "PartNo", "Brand", "Color", "Dimension",
    "Thickness", "Qty \nRequested",
)
COLUMN_COUNT = len(HEADERS)
ALLOWED_COLUMNS = {1, 2, 3, 4, 5, 10, 17}

def exact_number(value):
    """Reject values Excel would silently change; preserve decimal display scale."""
    number=Decimal(str(value));floating=float(number)
    if not number.is_finite() or not math.isfinite(floating) or Decimal(str(floating))!=number:
        raise ValueError('数字无法无损写入 Excel，需人工处理')
    places=max(0,-number.as_tuple().exponent)
    if places>200:raise ValueError('小数位数过多，无法安全显示')
    return floating, '0'+('.'+'0'*places if places else '')


def inspect_template(path: Path) -> dict:
    from openpyxl import load_workbook
    from openpyxl.utils import get_column_letter
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = workbook.worksheets[0]
        row = next(sheet.iter_rows(min_row=1, max_row=1, max_col=COLUMN_COUNT, values_only=True))
        for column in range(1, COLUMN_COUNT + 1):
            if normalize(row[column - 1]) != normalize(HEADERS[column - 1]):
                raise ValueError(f"模板 {get_column_letter(column)} 列标题不符合 QuickDice 约定")
        return {"sheet": sheet.title, "columns": COLUMN_COUNT, "source_rows": sheet.max_row,
                "headers": [str(value or "") for value in row],
                "notice": "仅读取标题。所有模板数据行均不导入。"}
    finally:
        workbook.close()


def item_row(slno: int, item: InvoiceItem, *, allow_empty_unit: bool = False) -> list:
    if isinstance(slno, bool) or not isinstance(slno, int) or slno <= 0:
        raise ValueError("SlNo 必须是有效正整数")
    if allow_empty_unit and not item.unit.strip():
        # Validate other existing constraints using a transient copy; the actual
        # exported Unit stays empty and must be authorized by the caller.
        replace(item,unit='validation-only').validate()
    else:item.validate()
    if not item.description.isascii():
        raise ValueError('Description 必须为英文；原始描述保留并等待翻译核对')
    if item.unit and not item.unit.isascii():
        raise ValueError('Unit 必须为票面英文单位；不可自动改写')
    row = [None] * COLUMN_COUNT
    row[0:5] = [slno, item.code or None, item.description, 1, exact_number(item.unit_price)[0]]
    row[9], row[16] = item.unit, exact_number(item.quantity)[0]
    return row


def export_items(path: Path, items: list[InvoiceItem], template: Path | None = None, *, data_origin: str = 'synthetic', allow_empty_unit: bool = False) -> dict:
    from openpyxl import Workbook, load_workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    if not items:
        raise ValueError("无商品行，不能导出")
    if data_origin == 'synthetic':
        # This exact label is supplied by our mock recognizer, never by a PDF.
        items = [replace(item, description=item.description.replace('[模拟商品]', '[SIMULATED]')) for item in items]
    # Validate the entire batch before touching a destination file.
    rows = [item_row(index, item, allow_empty_unit=allow_empty_unit) for index, item in enumerate(items, start=1)]
    headers = inspect_template(template)["headers"] if template else list(HEADERS)
    book = Workbook()
    sheet = book.active
    sheet.title = "DRY RUN Items"
    book.properties.title = "SIMULATED / 模拟数据 / 禁止作为真实财务凭证"
    if data_origin=='reviewed_pdf':
        sheet.title='REVIEW DRY RUN';book.properties.title='DRY RUN / 人工核对票面数据 / 未写入 ERP'
    elif data_origin!='synthetic':raise ValueError('未知数据来源')
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    for row in sheet.iter_rows():
        for cell in row:
            # Prevent invoice text/code beginning '=' from becoming executable formulas.
            if isinstance(cell.value, str):
                cell.data_type = "s"
            cell.alignment = Alignment(vertical="center", wrap_text=True)
    for cell in sheet[1]:
        cell.font = Font(name="Microsoft YaHei", bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="6852BB")
    for index in range(1, COLUMN_COUNT + 1):
        sheet.column_dimensions[get_column_letter(index)].width = {3: 48, 5: 15, 7: 22, 8: 20, 17: 18}.get(index, 15)
    sheet.row_dimensions[1].height = 36
    for index in range(2, len(items) + 2):
        sheet.row_dimensions[index].height = 32
        sheet.cell(index, 1).number_format = "0"
        sheet.cell(index, 5).number_format = exact_number(items[index-2].unit_price)[1]
        sheet.cell(index, 17).number_format = exact_number(items[index-2].quantity)[1]
    sheet.freeze_panes = "A2"
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.stem}.{uuid4().hex}.tmp.xlsx")
    try:
        book.save(temporary)
        validate_export(temporary, len(items), items)
        os.replace(temporary, path)
    finally:
        book.close()
        temporary.unlink(missing_ok=True)
    return {"path": str(path), "rows": len(items), "columns": COLUMN_COUNT, "data_starts_at": 2,
            "simulated": True, "header_is_not_data": True}


def validate_export(path: Path, expected_rows: int, expected_items: list[InvoiceItem] | None = None) -> None:
    from openpyxl import load_workbook
    book = load_workbook(path, read_only=True, data_only=False)
    try:
        sheet = book.worksheets[0]
        if sheet.max_column != COLUMN_COUNT or sheet.max_row != expected_rows + 1:
            raise ValueError("Excel 数据维度不符合 17 列约定")
        if [c.value for c in next(sheet.iter_rows(max_row=1))] != list(HEADERS):
            raise ValueError('Excel 标题与模板契约不一致')
        for index, row in enumerate(sheet.iter_rows(min_row=2), start=1):
            if type(row[0].value) is not int or row[0].value != index:
                raise ValueError("Excel SlNo 类型/序号错误")
            if type(row[3].value) is not int or row[3].value != 1:
                raise ValueError('Excel UoM 必须为数值 1')
            for col, cell in enumerate(row, start=1):
                if col not in ALLOWED_COLUMNS and cell.value is not None:
                    raise ValueError(f"Excel 禁填列 {col} 存在数据")
                if cell.data_type == "f":
                    raise ValueError("导出商品数据不得含公式")
            if expected_items is not None:
                item=expected_items[index-1]
                if (row[1].value,row[2].value,row[3].value,row[9].value)!=(item.code or None,item.description,1,item.unit or None):
                    raise ValueError(f'Excel 第 {index} 行文本与审核值不一致')
                if Decimal(str(row[4].value))!=Decimal(str(item.unit_price)) or Decimal(str(row[16].value))!=Decimal(str(item.quantity)):
                    raise ValueError(f'Excel 第 {index} 行数量或单价不能无损保存')
                if row[4].number_format!=exact_number(item.unit_price)[1] or row[16].number_format!=exact_number(item.quantity)[1]:
                    raise ValueError(f'Excel 第 {index} 行数字显示精度不一致')
    finally:
        book.close()

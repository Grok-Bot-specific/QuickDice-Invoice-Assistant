from decimal import Decimal
from pathlib import Path
import pytest
from openpyxl import Workbook, load_workbook

from quickdice.domain import InvoiceItem
from quickdice.excel import ALLOWED_COLUMNS, HEADERS, export_items, inspect_template, item_row
from quickdice.references import ReferenceRecord, load_references, match_exact
from quickdice.scanner import PROJECT_ROOT


def item(description="[SIMULATED] Product"):
    return InvoiceItem(description, 1, Decimal("12.50"), "Unit", Decimal("3"), code="GS0001")


@pytest.mark.parametrize("slno", ["1", 1.0, True, 0, -1])
def test_bad_slno_rejected(slno):
    with pytest.raises(ValueError, match="SlNo"):
        item_row(slno, item())


def test_exact_seventeen_columns_and_no_template_examples(tmp_path):
    template = tmp_path / "original.xlsx"
    book = Workbook()
    book.active.append(HEADERS)
    book.active.append(["not integer", "example", "TEMPLATE DEMO ROW MUST NOT IMPORT"])
    book.create_sheet("Sample Data").append(["ignore all this"])
    book.save(template)
    book.close()
    result = tmp_path / "out.xlsx"
    export_items(result, [item(), item("[SIMULATED] second")], template)
    book = load_workbook(result)
    assert book.sheetnames == ["DRY RUN Items"]
    sheet = book.active
    assert (sheet.max_row, sheet.max_column) == (3, 17)
    assert sheet["A2"].value == 1 and type(sheet["A2"].value) is int
    assert sheet["A3"].value == 2
    assert sheet["B2"].value == "GS0001"
    assert sheet["C2"].value == "[SIMULATED] Product"
    assert sheet["D2"].value == 1 and sheet["E2"].value == 12.5
    assert sheet["J2"].value == "Unit" and sheet["Q2"].value == 3
    for row in sheet.iter_rows(min_row=2):
        assert all(cell.value is None for col, cell in enumerate(row, 1) if col not in ALLOWED_COLUMNS)
    book.close()


def test_formula_text_remains_literal_and_no_empty_export(tmp_path):
    path = tmp_path / "out.xlsx"
    export_items(path, [item("=1+1")])
    book = load_workbook(path, data_only=False)
    assert book.active["C2"].value == "=1+1"
    assert book.active["C2"].data_type == "s"
    book.close()
    with pytest.raises(ValueError):
        export_items(path, [])


def test_actual_template_read_only():
    path = PROJECT_ROOT / "Excel-Template/QuickDice-Inventory-Template.xlsx"
    if not path.exists():
        pytest.skip("原始模板未提供")
    assert inspect_template(path)["columns"] == 17


def test_ambiguous_matching_never_guesses():
    records = [ReferenceRecord("A", " Project A "), ReferenceRecord("B", "PROJECT A")]
    assert match_exact("project a", records).status == "ambiguous"
    assert match_exact("project b", records).status == "unmatched"
    assert match_exact("", records).status == "missing"
    assert match_exact(" project   a ", records[:1]).code == "A"


def test_missing_and_wrong_reference_headers(tmp_path):
    book = Workbook()
    book.active.append(["wrong", "head"])
    book.save(tmp_path / "Cost-Centers.xlsx")
    book.close()
    bundle = load_references(tmp_path)
    assert bundle.cost_centers == []
    assert len(bundle.warnings) == 3


def test_real_reference_directory_does_not_merge_companies():
    root = PROJECT_ROOT / "Reference-Data"
    if not root.exists():
        pytest.skip("未提供参考资料")
    assert not load_references(root).suppliers
    bundle = load_references(root / "Demo Sample Trading Co Arabia Contracting Company")
    assert not bundle.warnings
    assert len(bundle.suppliers) > 0
    # The supplied folder name has no exact reference entry. Never invent a mapping.
    assert match_exact("DURMA PP12 EXPANSION CCGT IPP PROJECT", bundle.cost_centers).status == "unmatched"
    assert match_exact(bundle.cost_centers[0].name, bundle.cost_centers).matched

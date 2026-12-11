"""阿语不进 ERP 英文框（用户 2026-12-05：单位、供应商名称不能写成阿拉伯文）。"""
import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from quickdice.erp import units  # noqa: E402
from quickdice.erp.entrydata import _dec, _lines, ascii_digits  # noqa: E402


def test_arabic_units_become_english():
    assert units.english_unit("حبة") == "PCS"
    assert units.english_unit("الكرتون") == "CTN"
    assert units.english_unit("ساعة") == "Hour"
    assert units.english_unit("م3") == "M3"
    assert units.english_unit("PCS / حبة") == "PCS"
    assert units.english_unit("شيء غريب") == ""          # 对照不上：清空交给推断
    assert units.english_unit("Hour") == "Hour"          # 英文原样


def test_fill_never_keeps_arabic_when_models_fail(monkeypatch, tmp_path):
    monkeypatch.setattr(units, "infer", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("429")))
    monkeypatch.setattr(units, "_infer_gemini", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("429")))
    lines = [{"description": "Cement bag", "unit": "شيء غريب"}, {"description": "Transport charge", "unit": "حبة"}]
    units.fill(lines, register_file=tmp_path / "reg.json")
    assert [l["unit"] for l in lines] == ["PCS", "PCS"]
    assert not any(units._ARABIC.search(l["unit"]) for l in lines)


def test_arabic_digits_and_decimal_point():
    assert ascii_digits("٣٧٠٥٠٦٣٨٨٩٠٠٠٠٣") == "370506388900003"
    assert _dec("١٢٫٥") == Decimal("12.5")               # 原来变成 125
    line = _lines({"lines": [{"code": "٩٩٢٣٩", "description": "Grinder brush / فحمات صاروخ", "quantity": "٦",
                              "unit_price": "٧٫٨٣", "unit": "حبة"}]})[0]
    assert line["code"] == "99239" and line["quantity"] == "6" and line["unit_price"] == "7.83"
    assert line["unit"] == "PCS" and "فحمات" not in line["description"]


def test_supplier_english_name_never_arabic():
    import erp_entry as e
    assert e.english_supplier_name({"supplier_details": {"supplier_name_en": "Masdar Co"}}) == "Masdar Co"
    assert e.english_supplier_name({"supplier_name": "شركة زيكسو\nZIXO Company"}) == "ZIXO Company"
    assert e.english_supplier_name({"supplier_name": "شركة الطلب المميز"}) == ""
    assert "account_head_name" in e._ENGLISH_ONLY and "supplier_name_en" in e._ENGLISH_ONLY


def test_upload_text_strips_arabic():
    import erp_entry as e
    assert e.upload_text({"description": "Cement / اسمنت", "unit": "كيس"}) == ("Cement", "BAG")
    assert e.upload_text({"description": "Rental service", "unit": "شيء"}) == ("Rental service", "LOT")

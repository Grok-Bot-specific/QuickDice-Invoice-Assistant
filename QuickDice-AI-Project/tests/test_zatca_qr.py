"""ZATCA 二维码交叉校验：TLV 解码、比对规则、PDF 端到端、build() 接入。"""
import base64
import json

import pytest

from quickdice import zatca_qr


def tlv(*pairs):
    raw = b"".join(bytes([tag, len(v.encode())]) + v.encode() for tag, v in pairs)
    return base64.b64encode(raw).decode()


SAMPLE = tlv((1, "شركة عثايم للمقاولات"), (2, "300355662700003"),
             (3, "2026-10-10T09:57:38Z"), (4, "1,139.99"), (5, "148.69"))


def _fields() -> dict:
    fields = zatca_qr.decode_tlv(SAMPLE)
    assert fields is not None
    return fields


def test_decode_tlv_reads_arabic_and_amounts():
    fields = _fields()
    assert fields["seller_name"] == "شركة عثايم للمقاولات"
    assert fields["seller_vat"] == "300355662700003"
    assert fields["invoice_total"] == "1,139.99"


@pytest.mark.parametrize("text", ["https://digital-camscannercn.onelnk.com/KDW4/6d694", "QRCode Test", ""])
def test_non_zatca_codes_are_rejected(text):
    # 样票实测出现过扫描 App 广告链接与 "QRCode Test" 占位码
    assert zatca_qr.decode_tlv(text) is None


def test_compare_matches_with_comma_and_rounding():
    fields = _fields()
    assert zatca_qr.compare(fields, supplier_vat="300 355 662 700 003", invoice_total="1139.995",
                            vat_amount="148.69 SAR", invoice_date="2026-10-11") == []


def test_compare_flags_buyer_vat_taken_as_supplier():
    fields = _fields()
    found = zatca_qr.compare(fields, supplier_vat="377830977100003", company_vat="377830977100003")
    assert [f["label"] for f in found] == ["二维码VAT不符"]
    assert "R-45" in found[0]["note"]


def test_compare_flags_amounts_and_date():
    fields = _fields()
    found = zatca_qr.compare(fields, invoice_total="1193.99", vat_amount="14.87", invoice_date="2028-10-10")
    assert [f["field"] for f in found] == ["invoice_total", "vat_amount", "invoice_date"]


def test_arabic_indic_digits_compare_equal():
    fields = _fields()
    assert zatca_qr.compare(fields, supplier_vat="٣٠٠٣٥٥٦٦٢٧٠٠٠٠٣") == []


def _qr_pdf(path, text):
    zxingcpp = pytest.importorskip("zxingcpp")
    pymupdf = pytest.importorskip("pymupdf")
    import numpy as np
    barcode = zxingcpp.create_barcode(text, zxingcpp.BarcodeFormat.QRCode)
    image = zxingcpp.write_barcode_to_image(barcode, scale=8)
    gray = np.asarray(image, dtype=np.uint8)
    pix = pymupdf.Pixmap(pymupdf.csGRAY, gray.shape[1], gray.shape[0], gray.tobytes(), False)
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "TAX INVOICE")
    page.insert_image(pymupdf.Rect(400, 80, 520, 200), pixmap=pix)
    doc.save(path)


def test_scan_pdf_end_to_end_and_cache(tmp_path):
    pdf = tmp_path / "inv.pdf"
    _qr_pdf(pdf, SAMPLE)
    result = zatca_qr.check_many(
        [{"invoice_no": "11947", "source_pdf": str(pdf), "supplier_vat": "300355662700003",
          "invoice_total": "1200.00"}], tmp_path / "cache.json")["11947"]
    assert result["status"] == "ok"
    assert result["decoder"].startswith("zxing@")
    assert [m["label"] for m in result["mismatches"]] == ["二维码总额不符"]
    cache = json.loads((tmp_path / "cache.json").read_text(encoding="utf-8"))
    assert len(cache) == 1 and next(iter(cache)).startswith(f"v{zatca_qr.CACHE_VERSION}:")


def test_gray_does_not_overflow_on_white_rgb():
    pymupdf = pytest.importorskip("pymupdf")
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 4, 4), False)
    pix.set_rect(pix.irect, (255, 255, 255))
    assert int(zatca_qr._gray(pix).min()) == 255      # uint16 溢出时白色会变成灰/黑


def test_missing_pdf_is_not_an_issue():
    result = zatca_qr.check("", supplier_vat="300355662700003")
    assert result["status"] == "no_pdf" and result["mismatches"] == []


def test_build_adds_qr_issue_without_changing_values(tmp_path):
    from quickdice.erp import entrydata
    pdf = tmp_path / "inv.pdf"
    _qr_pdf(pdf, SAMPLE)
    batch_dir = tmp_path / "ext" / "company-1" / "phase2ba3-ai" / "b1"
    batch_dir.mkdir(parents=True)
    (batch_dir / "batch.json").write_text(json.dumps({"files": {"id1": {"source": str(pdf)}}}), encoding="utf-8")
    model = {
        "invoice_info": {"supplier_invoice_no": "11947", "invoice_date": "2026-10-10"},
        "supplier_info": {"supplier_name": "X", "supplier_vat_number": "300422663100009"},
        "totals": {"amount_before_tax": "991.30", "vat_amount": "148.69", "invoice_total": "1139.99"},
        "items": [{"code": "A1", "english_description": "Paint", "quantity": "1", "unit_price": "991.30"}],
    }
    (batch_dir / "x.extraction.json").write_text(
        json.dumps({"identity": "id1", "original_model_output": model}), encoding="utf-8")
    rows = entrydata.build(preflight_dir=tmp_path / "none", out_path=tmp_path / "out.json",
                           infer_units=False, infer_arabic=False, extraction_root=tmp_path / "ext",
                           qr_cache_path=tmp_path / "qr.json")
    row = rows["11947"]
    assert "二维码VAT不符" in row["issues"]
    assert row["supplier_vat"] == "300422663100009"          # 识别值原样保留，不被二维码覆盖
    assert row["qr_check"]["fields"]["seller_vat"] == "300355662700003"

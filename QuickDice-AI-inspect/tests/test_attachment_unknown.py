"""2026-12-06 实测：AI 配额用完（429）读不出附件，被当成「无附件」去补传，给本来有附件的凭证重复上传。"""
from quickdice_inspect.comparator import compare_invoice
from quickdice_inspect.config import InspectConfig
from quickdice_inspect.models import CheckStatus, ErpSnapshot, InvoiceExpected


def _attachment_item(present):
    exp = InvoiceExpected(pdf_path="x.pdf", filename="PUR-2026-000001=1101=62452.pdf", voucher_no="PUR-2026-000001",
                          invoice_no="62452")
    snap = ErpSnapshot()
    snap.attachment_present = present
    checks = compare_invoice(exp, snap, InspectConfig())
    return next(c for c in checks if c.key == "attachment")


def test_unknown_attachment_is_not_missing_and_not_fixable():
    item = _attachment_item(None)
    assert item.status == CheckStatus.SKIPPED
    assert not item.fixable


def test_really_missing_still_fixable():
    item = _attachment_item(False)
    assert item.actual == "无附件" and item.fixable

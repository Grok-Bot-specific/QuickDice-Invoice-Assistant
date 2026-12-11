"""发票号强校验（2026-12-06）：凭证号对了、发票号对不上 → 不是同一张票，只读不改。
实测：未录的退款收据「00025 2026-08-19.pdf」被按前缀认成凭证号 PUR-2026-00025（年初另一张真凭证）。"""
from quickdice_inspect.erp_inspector import invoice_no_mismatch


def test_mismatch_blocks():
    assert "00025" in invoice_no_mismatch("00025", "INV-778")


def test_same_after_normalising_passes():
    assert invoice_no_mismatch("INV/2026/2971", "INV-2026-2971") == ""
    assert invoice_no_mismatch("c 38435", "C38435") == ""


def test_erp_matching_filename_passes_even_if_ai_misread():
    # 2026-12-06 实测：票面印着订单号，AI 读成别的号；ERP 与文件名一致就是同一张票
    assert invoice_no_mismatch("1025005803", "5254", "5254") == ""
    assert invoice_no_mismatch("A2404551", "A24054551", "A24054551") == ""
    assert invoice_no_mismatch("38435", "C 38435", "C 38435") == ""
    # 文件名也对不上（00025 那种）照旧拦
    assert invoice_no_mismatch("00025", "INV-778", "") != ""
    assert invoice_no_mismatch("00025", "INV-778", "00025") != ""


def test_filename_invoice_no_only_for_entered_names():
    from quickdice_inspect.erp_inspector import filename_invoice_no
    assert filename_invoice_no("PUR-2026-020469=1112=5254.pdf") == "5254"
    assert filename_invoice_no(r"C:\x\PUR-2026-020392=1110=C 38435.pdf") == "C 38435"
    assert filename_invoice_no("00025 2026-08-19.pdf", "PUR-2026-") == ""


def test_unreadable_side_does_not_block():
    assert invoice_no_mismatch("153", "") == ""
    assert invoice_no_mismatch("", "153") == ""

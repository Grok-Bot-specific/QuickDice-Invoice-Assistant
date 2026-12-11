"""2026-12-07 实测：ERP 编码命中物料主档时把描述换成主档名称，检查应用误当成上传失败、重传 3 次。

020435 第 4 行：票面 06599「Unified braised beef noodles 108g*24」，ERP 06.599「Instant noodles」，
数量 5、单价 72 都对。020374 第 1 行：RN.TL-00028 被别家票占成「42m diesel wheel telescopic boom lift」。
"""
from quickdice_inspect.comparator import compare_invoice, master_renamed
from quickdice_inspect.config import InspectConfig
from quickdice_inspect.models import ErpSnapshot, InvoiceExpected, LineItemData


def _line(code, desc, qty, price):
    return LineItemData(item_code=code, description=desc, qty=qty, unit_price=price)


def _check(exp_lines, act_lines):
    exp = InvoiceExpected(pdf_path="x.pdf", filename="PUR-2026-020435=1114=0005-57485.pdf",
                          voucher_no="PUR-2026-020435", invoice_no="0005-57485")
    exp.lines = exp_lines
    snap = ErpSnapshot()
    snap.lines = act_lines
    return next(c for c in compare_invoice(exp, snap, InspectConfig()) if c.key == "line_items")


def test_master_rename_with_same_code_qty_price_is_not_retried():
    item = _check(
        [_line("03190", "White garlic kg", "1.00", "35.00"),
         _line("06599", "Unified braised beef noodles 108g*24", "5.00", "72.00")],
        [_line("03.190", "White garlic kg", "1", "35"),
         _line("06.599", "Instant noodles", "5", "72")],
    )
    assert "主档换名" in item.detail
    assert not item.fixable
    # 日志要带原文，事后能直接判断是谁的问题
    assert "Unified braised beef noodles" in item.detail and "Instant noodles" in item.detail


def test_real_replacement_still_retried():
    # 数量对不上 = 真换成了别的东西，照旧重传
    item = _check([_line("06599", "Unified braised beef noodles", "5", "72")],
                  [_line("06.599", "Instant noodles", "1", "35")])
    assert "被替换/不符" in item.detail
    assert item.fixable


def test_item_dash_code_never_counts_as_rename():
    assert not master_renamed(_line("ITEM-001", "a", "1", "2"), _line("ITEM-001", "b", "1", "2"))


def test_rename_check_accepts_entry_dicts():
    # 重传读回时：entry 行是 dict(code/quantity/unit_price)，AI 读回的也是 dict
    want = {"code": "RNTL-00028", "description": "BOBCAT WITH OPERATOR", "quantity": "288", "unit_price": "42.31"}
    got = {"code": "RN.TL-00028", "description": "42m diesel wheel telescopic boom lift", "quantity": 288, "unit_price": 42.31}
    assert master_renamed(want, got)

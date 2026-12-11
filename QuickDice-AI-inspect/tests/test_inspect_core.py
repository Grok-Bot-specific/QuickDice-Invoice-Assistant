"""离线单元测试：凭证号后缀补全、13 项核对规则、金额微调、DOCX 报告与网络恢复上限。"""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import zipfile

from quickdice_inspect.comparator import (
    compare_invoice,
    compute_supplier_detail_patches,
    tune_lines_for_vat_and_total,
)
from quickdice_inspect.config import InspectConfig, load_config, save_config
from quickdice_inspect.expected import match_cost_center
from quickdice_inspect.models import (
    CheckStatus,
    ErpSnapshot,
    InspectResult,
    InvoiceExpected,
    LineItemData,
    SupplierDetailsData,
)
from quickdice_inspect.network_guard import recover_blank_register
from quickdice_inspect.orientation import detect_reading_direction
from quickdice_inspect.report_docx import generate_docx_report
from quickdice_inspect.voucher_parser import parse_invoice_filename


def test_voucher_parser_full_and_suffix():
    p1 = parse_invoice_filename("PUR-2026-020217=1011=2026-00408")
    assert p1.voucher_no == "PUR-2026-020217"
    assert p1.voucher_source == "full"
    assert p1.invoice_no == "2026-00408"

    p2 = parse_invoice_filename("012356=1011=INV-889", voucher_prefix="PUR-2026-")
    assert p2.voucher_no == "PUR-2026-012356"
    assert p2.voucher_source == "suffix_expanded"
    assert p2.invoice_no == "INV-889"

    p3 = parse_invoice_filename("035659——INV-77-20261011", voucher_prefix="PUR-2026-")
    assert p3.voucher_no == "PUR-2026-035659"
    assert p3.voucher_source == "suffix_expanded"
    assert p3.invoice_no == "INV-77"

    p4 = parse_invoice_filename("035659", voucher_prefix="PUR-2026-")
    assert p4.voucher_no == "PUR-2026-035659"
    assert p4.voucher_source == "suffix_expanded"


def test_cost_center_skip_when_missing_table_or_unrelated_folder():
    cc, skip = match_cost_center("Power Workshop", [])
    assert cc == "" and "未提供" in skip

    table = [("CC01", "Power Workshop Project Department"), ("CC02", "Yanbu Project")]
    cc2, skip2 = match_cost_center("Power Workshop", table)
    assert cc2 == "Power Workshop Project Department" and skip2 == ""

    cc3, skip3 = match_cost_center("10月份杂项", table)
    assert cc3 == "" and "未匹配" in skip3


def test_supplier_detail_patches_follow_quickdice_rules():
    # VAT 一致：只补空字段，不覆盖已有值，票面没有的跳过
    exp = SupplierDetailsData(
        supplier_name_en="NEW NAME",
        supplier_vat="377491771800003",
        building_number="1234",
        postal_code="12624",
        city_en="",  # 票面无
    )
    act = SupplierDetailsData(
        supplier_name_en="OLD BRANCH NAME",
        supplier_vat="377491771800003",
        building_number="",
        postal_code="12624",
        city_en="Riyadh",
    )
    patches, vat_diff = compute_supplier_detail_patches(exp, act)
    assert vat_diff is False
    assert patches == {"building_number": "1234"}

    # VAT 不同：用新票有值字段替换
    act_diff = SupplierDetailsData(
        supplier_name_en="OLD NAME",
        supplier_vat="300000000000003",
    )
    patches2, vat_diff2 = compute_supplier_detail_patches(exp, act_diff)
    assert vat_diff2 is True
    assert patches2["supplier_vat"] == "377491771800003"
    assert patches2["supplier_name_en"] == "NEW NAME"


def test_tune_lines_uses_discount_or_unit_price():
    # 当前税前 550.05，目标含税 632.50 / VAT 82.50 → 目标税前 550.00，优先用 Discount 吸收 0.05
    lines = [LineItemData(row_no=1, description="Service", qty="1", unit_price="550.05", discount="0")]
    tuned, note = tune_lines_for_vat_and_total(lines, target_vat="82.50", target_total="632.50")
    assert "Discount" in note
    assert Decimal(tuned[0].discount) == Decimal("0.05")

    # 当前税前 549.90，低于目标 550.00 → 调 Unit Price
    lines2 = [LineItemData(row_no=1, description="Service", qty="2", unit_price="274.95", discount="0")]
    tuned2, note2 = tune_lines_for_vat_and_total(lines2, target_vat="82.50", target_total="632.50")
    assert "Unit Price" in note2
    assert Decimal(tuned2[0].unit_price) == Decimal("275")


def test_compare_invoice_rules_and_locked_voucher():
    cfg = InspectConfig(amount_loose_tolerance=10.0, vat_total_tolerance=0.01)
    exp = InvoiceExpected(
        pdf_path="D:/invoices/020217=1011=2026-00408.pdf",
        voucher_no="PUR-2026-020217",
        invoice_no="2026/00408",
        voucher_date="2026-10-11",
        invoice_date="2026-10-11",
        supply_date="2026-10-11",
        effective_date="2026-10-11",
        due_date="2026-10-11",
        supplier_code="L07304",
        supplier_vat="377491771800003",
        purchase_account="Hiring of Support Services",
        cost_center="",
        cost_center_skip_reason="未提供 Cost-Centers 表格文件，跳过成本中心核对",
        lines=[LineItemData(row_no=1, description="Power Workshop- Business Visa Extension", qty="1", unit_price="550")],
        amount_total="550.00",
        vat_total="82.50",
        grand_total="632.50",
    )
    act = ErpSnapshot(
        voucher_no="PUR-2026-020217",
        invoice_no="2026/00408",
        voucher_date="11-Oct-2026",
        invoice_date="11-Oct-2026",
        supply_date="11-Oct-2026",
        supplier_code="L07304",
        supplier_vat="377491771800003",
        effective_date="11-Oct-2026",
        due_date="11-Oct-2026",
        purchase_account="Hiring of Support Services",
        lines=[LineItemData(row_no=1, description="Power Workshop- Business Visa Extension", qty="1", unit_price="550")],
        amount_total="552.00",  # 宽松容差内，不判错
        vat_total="82.50",
        grand_total="632.50",
        attachment_present=True,
        attachment_invoice_no="2026/00408",
    )
    checks = {c.key: c for c in compare_invoice(exp, act, cfg)}
    assert checks["invoice_no"].status == CheckStatus.MATCH
    assert checks["cost_center"].status == CheckStatus.SKIPPED
    assert checks["line_items"].status == CheckStatus.MATCH
    assert checks["vat_and_total"].status == CheckStatus.MATCH
    assert checks["attachment"].status == CheckStatus.MATCH

    # 锁定单 + 附件发票号不符 → 标为 LOCKED 且不可自动改
    act.is_locked = True
    act.attachment_invoice_no = "WRONG-999"
    checks2 = {c.key: c for c in compare_invoice(exp, act, cfg)}
    assert checks2["attachment"].status == CheckStatus.LOCKED
    assert checks2["attachment"].fixable is False


def test_reading_direction_ltr_and_rtl():
    assert detect_reading_direction("Tax Invoice 2026/00408 Subtotal SR 550.00") == "ltr"
    assert detect_reading_direction("فاتورة ضريبية شركة سهام الامل المحدودة حي الوزارات الرياض") == "rtl"


def test_docx_report_generation(tmp_path: Path):
    cfg = InspectConfig()
    exp = InvoiceExpected(pdf_path="D:/test.pdf", voucher_no="PUR-2026-020217", invoice_no="2026/00408")
    act = ErpSnapshot(voucher_no="PUR-2026-020217", invoice_no="2026/00408", attachment_present=True, attachment_invoice_no="2026/00408")
    checks = compare_invoice(exp, act, cfg)
    res = InspectResult(
        voucher_no="PUR-2026-020217",
        invoice_no="2026/00408",
        pdf_path="D:/test.pdf",
        mode="audit_only",
        overall_status="通过",
        checks=checks,
    )
    out = generate_docx_report([res], tmp_path / "report.docx", mode_label="仅核对")
    assert out.is_file()
    with zipfile.ZipFile(out, "r") as zf:
        xml = zf.read("word/document.xml").decode("utf-8")
        assert "PUR-2026-020217" in xml
        assert "2026/00408" in xml


def test_config_roundtrip_any_drive(tmp_path: Path):
    cfg = InspectConfig(invoices_dir="D:/MyInvoices", output_dir="F:/Reports", mode="audit_and_fix")
    save_config(cfg, tmp_path)
    loaded = load_config(tmp_path)
    assert loaded.invoices_dir == "D:/MyInvoices"
    assert loaded.output_dir == "F:/Reports"
    assert loaded.mode == "audit_and_fix"


def test_recover_blank_register_respects_max_retries():
    calls = {"n": 0}

    def _populated():
        calls["n"] += 1
        return calls["n"] >= 4  # 第 2 次刷新后恢复

    ok, _msg = recover_blank_register(None, _populated, max_retries=3)
    assert ok is True


# ---- 保存 / 放弃表单安全性（防止假「已保存」与 WM_CLOSE 误存） ----

class _FakeBridge:
    def __init__(self, erp):
        self._erp = erp

    def import_module(self, name):
        return self._erp if name == "erp_entry" else None


class _FakeErp:
    def __init__(self, *, has_save=True, save_raises=False, has_discard=True):
        self.calls = []
        if has_save:
            def save_voucher(form, voucher_no=""):
                self.calls.append("save")
                if save_raises:
                    raise RuntimeError("ERP 拒绝保存：Cannot continue saving with errors")
            self.save_voucher = save_voucher
        if has_discard:
            def discard_form(form):
                self.calls.append("discard")
                return True
            self.discard_form = discard_form

    def close_form(self, win):  # WM_CLOSE：对 Edit Form 会被 ERP 当成保存，绝不能被调用
        self.calls.append("close_form")
        return True


def _make_inspector(erp, tmp_path):
    from quickdice_inspect.erp_inspector import ErpInspector

    return ErpInspector(InspectConfig(), _FakeBridge(erp))


def test_discard_edit_form_never_uses_wm_close():
    from quickdice_inspect.network_guard import discard_edit_form

    erp = _FakeErp()
    assert discard_edit_form(erp, object()) is True
    assert erp.calls == ["discard"]

    erp_no_discard = _FakeErp(has_discard=False)
    logs = []
    assert discard_edit_form(erp_no_discard, object(), logs.append) is False
    assert "close_form" not in erp_no_discard.calls
    assert logs


def test_close_without_save_uses_discard(tmp_path):
    erp = _FakeErp()
    insp = _make_inspector(erp, tmp_path)
    assert insp._close_without_save(object()) is True
    assert erp.calls == ["discard"]


def test_save_missing_or_rejected_is_not_reported_saved(tmp_path):
    from quickdice_inspect.erp_inspector import ErpInspector
    from quickdice_inspect.models import CheckItem

    ok, _ = _make_inspector(_FakeErp(), tmp_path)._save_and_close(object(), "PUR-1")
    assert ok is True

    ok, err = _make_inspector(_FakeErp(has_save=False), tmp_path)._save_and_close(object(), "PUR-1")
    assert ok is False and "save_voucher" in err

    ok, err = _make_inspector(_FakeErp(save_raises=True), tmp_path)._save_and_close(object(), "PUR-1")
    assert ok is False and "拒绝保存" in err

    checks = [
        CheckItem("line_items", "明细", "a", "b", CheckStatus.FIXED, fixable=True),
        CheckItem("invoice_no", "发票号", "x", "x", CheckStatus.MATCH),
    ]
    actions = ["明细重传成功（第 1 次）"]
    ErpInspector._mark_unsaved(checks, actions, err)
    assert checks[0].status == CheckStatus.NEEDS_MANUAL
    assert checks[1].status == CheckStatus.MATCH
    assert ErpInspector._summarize_status(checks, actions) == "需人工处理"

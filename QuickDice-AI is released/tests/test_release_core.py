"""QuickDice AI Released 离线核心单测（9 项核对、发布弹窗分类、假 ERP 发布闭环、台账与 DOCX）。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import zipfile

from quickdice_release.bridge import QuickDiceBridge
from quickdice_release.comparator import all_checks_passed, compare_release_invoice
from quickdice_release.config import ReleaseConfig, load_config, save_config
from quickdice_release.erp_releaser import ErpReleaser, classify_post_dialog, is_form_already_released
from quickdice_release.expected import apply_reporting_dates, match_cost_center
from quickdice_release.ledger import ReleaseLedger
from quickdice_release.models import CheckStatus, ErpSnapshot, InvoiceExpected, ReleaseResult
from quickdice_release.report_docx import generate_release_docx_report
from quickdice_release.store import load_expected_list, load_results_map, save_expected_list, save_results_map
from quickdice_release.voucher_parser import parse_invoice_filename


def test_voucher_parser():
    p1 = parse_invoice_filename("PUR-2026-018804=1004=RN2026-001701")
    assert p1.voucher_no == "PUR-2026-018804"
    assert p1.invoice_no == "RN2026-001701"

    p2 = parse_invoice_filename("018804=1004=RN2026-001701", "PUR-2026-")
    assert p2.voucher_no == "PUR-2026-018804"
    assert p2.voucher_source == "suffix_expanded"

    p3 = parse_invoice_filename("RN2026-001701")
    assert p3.voucher_no == ""
    assert p3.voucher_source == "missing"


def test_reporting_dates_and_cost_center():
    assert apply_reporting_dates("2026-09-15", "2026-10", "monthly") == (
        "2026-10-01", "2026-09-15", "2026-10-01", "2026-09-15", "2026-09-15"
    )
    assert apply_reporting_dates("2026-10-04", "2026-10", "monthly") == (
        "2026-10-04", "2026-10-04", "2026-10-04", "2026-10-04", "2026-10-04"
    )
    cc, skip = match_cost_center("DURMA PP12 EXPANSION CCGT IPP PROJECT", [("CC01", "DURMA PP12 EXPANSION CCGT IPP PROJECT")])
    assert cc == "DURMA PP12 EXPANSION CCGT IPP PROJECT"
    assert skip == ""
    cc2, skip2 = match_cost_center("1001-1012", [])
    assert cc2 == "" and "跳过" in skip2


def _make_matching_pair() -> tuple[InvoiceExpected, ErpSnapshot]:
    exp = InvoiceExpected(
        pdf_path="E:/demo/PUR-2026-018804.pdf",
        voucher_no="PUR-2026-018804",
        invoice_no="RN2026-001701",
        voucher_date="2026-10-04",
        invoice_date="2026-10-04",
        supply_date="2026-10-04",
        effective_date="2026-10-04",
        due_date="2026-10-04",
        purchase_account="Cost of Goods Sold (Materials Only)",
        cost_center="DURMA PP12 EXPANSION CCGT IPP PROJECT",
        recognized=True,
    )
    snap = ErpSnapshot(
        voucher_no="PUR-2026-018804",
        invoice_no="RN2026-001701",
        voucher_date="04-Oct-2026",
        invoice_date="04-Oct-2026",
        supply_date="04-Oct-2026",
        effective_date="04-Oct-2026",
        due_date="04-Oct-2026",
        purchase_account="Cost of Goods Sold (Materials Only)",
        cost_center="DURMA PP12 EXPANSION CCGT IPP PROJECT",
        attachment_present=True,
        attachment_invoice_no="RN2026-001701",
    )
    return exp, snap


def test_comparator_all_9_pass():
    exp, snap = _make_matching_pair()
    checks = compare_release_invoice(exp, snap)
    assert len(checks) == 9
    assert all_checks_passed(checks)


def test_comparator_purchase_account_empty_expected_allows_nonempty_erp():
    exp, snap = _make_matching_pair()
    exp.purchase_account = ""
    checks = compare_release_invoice(exp, snap)
    pa = next(c for c in checks if c.key == "purchase_account")
    assert pa.status == CheckStatus.MATCH
    assert "Cost of Goods Sold" in pa.detail
    assert all_checks_passed(checks)

    snap.purchase_account = ""
    checks2 = compare_release_invoice(exp, snap)
    assert not all_checks_passed(checks2)


def test_comparator_blocks_on_any_mismatch_or_missing_attachment():
    exp, snap = _make_matching_pair()
    snap.due_date = "05-Oct-2026"
    assert not all_checks_passed(compare_release_invoice(exp, snap))

    exp2, snap2 = _make_matching_pair()
    snap2.attachment_present = False
    snap2.attachment_invoice_no = ""
    checks = compare_release_invoice(exp2, snap2)
    att = next(c for c in checks if c.key == "attachment")
    assert att.status == CheckStatus.MISSING
    assert not all_checks_passed(checks)


def test_classify_post_dialog():
    assert classify_post_dialog("Voucher is not Verified.", "Click Yes If you want to verify and Approve this voucher.") == "verify_and_approve"
    assert classify_post_dialog("Approval Successful", "VAT Purchase Bill has been Approved.") == "approval_success"
    assert classify_post_dialog("Purchase Bill Posted Successfully.", "VAT Purchase Bill has been posted to the Accounting Books.") == "posted_success"
    assert classify_post_dialog("Confirm", "Close the application?") == "confirm_close_app"
    assert classify_post_dialog("Purchase Bill Posted Already.", "This VAT Purchase Bill is already posted to your ledgers.") == "posted_already"
    assert classify_post_dialog("Database Error", "Unable to connect") == "error"
    # Register 列表刷新失败与发布无关：忽略继续，不能当发布报错熔断
    assert classify_post_dialog("Error Occured", "Error on Retrieving VAT Purchase Register.") == "ignorable"


@dataclass
class _Rect:
    left: int = 0
    top: int = 0
    right: int = 1920
    bottom: int = 1008


class _FakeBtn:
    def __init__(self, text: str, enabled: bool = True, cid: int = 1, on_click=None):
        self._text = text
        self._enabled = enabled
        self._cid = cid
        self._on_click = on_click

    def window_text(self) -> str:
        return self._text

    def class_name(self) -> str:
        return "Button"

    def control_id(self) -> int:
        return self._cid

    def is_enabled(self) -> bool:
        return self._enabled

    def rectangle(self):
        return _Rect(980, 975, 1080, 1000)

    def click_input(self):
        if self._on_click:
            self._on_click()


class _FakeDialog:
    def __init__(self, title: str, body: str, btn_text: str, btn_id: int, on_click):
        self._title = title
        self._body = body
        self.visible = True
        self._btn = _FakeBtn(btn_text, cid=btn_id, on_click=self._handle_click)
        self._on_click = on_click

    def _handle_click(self):
        self.visible = False
        self._on_click()

    def is_visible(self) -> bool:
        return self.visible

    def class_name(self) -> str:
        return "#32770"

    def window_text(self) -> str:
        return self._title

    def descendants(self):
        return [self._btn, _FakeStatic(self._body)]


class _FakeStatic:
    def __init__(self, text: str):
        self._text = text

    def class_name(self) -> str:
        return "Static"

    def window_text(self) -> str:
        return self._text

    def control_id(self) -> int:
        return 65535


class _FakeForm:
    def __init__(self, released: bool = False):
        self.released = released
        self.open = True

    def window_text(self) -> str:
        return "VAT Purchase Edit Form // test"

    def rectangle(self):
        return _Rect()

    def descendants(self):
        en = not self.released
        return [
            _FakeBtn("Update", enabled=en),
            _FakeBtn("Save & Close", enabled=en),
            _FakeBtn("Verify", enabled=en),
            _FakeBtn("Approve", enabled=en),
            _FakeBtn("Post to Ledgers", enabled=True),
        ]


def test_is_form_already_released():
    f_open = _FakeForm(released=False)
    assert is_form_already_released(f_open)[0] is False
    f_done = _FakeForm(released=True)
    assert is_form_already_released(f_done)[0] is True


def test_fake_erp_release_full_flow(tmp_path: Path):
    form = _FakeForm(released=False)
    dialogs: list[_FakeDialog] = []
    clicks: list[tuple[int, int]] = []
    closed_by_back = []

    def _spawn_step3():
        def _finish():
            form.released = True
        dialogs.append(_FakeDialog("Purchase Bill Posted Successfully.", "VAT Purchase Bill has been posted to the Accounting Books.", "确定", 1, _finish))

    def _spawn_step2():
        dialogs.append(_FakeDialog("Approval Successful", "VAT Purchase Bill has been Approved.", "确定", 1, _spawn_step3))

    class _FakeErp:
        def windows(self):
            return [d for d in dialogs if d.is_visible()]

        def find(self, title: str):
            if "VAT Purchase Edit Form" in title and form.open:
                return form
            return None

        def activate(self, win, maximize: bool = False):
            pass

        def click(self, x: int, y: int, wait: float = 0.0):
            clicks.append((x, y))
            # 点击 Post to Ledgers 区域 → 触发第一个弹窗
            if 950 <= x <= 1120 and y >= 960:
                dialogs.append(_FakeDialog("Voucher is not Verified.", "Click Yes If you want to verify and Approve", "是(Y)", 6, _spawn_step2))
            # 点击右上角 X → 关闭表单
            if x >= 1880 and y <= 40:
                form.open = False

        def read_voucher_no(self, _form):
            return "PUR-2026-018804"

        def close_form(self, _form):
            closed_by_back.append(True)
            form.open = False

    cfg = ReleaseConfig(output_dir=str(tmp_path), minimize_ribbon=False, widen_voucher_col=False)
    bridge = QuickDiceBridge(tmp_path)
    releaser = ErpReleaser(cfg, bridge, erp_override=_FakeErp())

    exp, snap = _make_matching_pair()
    from quickdice_release.erp_locator import LocateResult

    class _StubLocator:
        def open_voucher(self, vno: str):
            return LocateResult(True, vno, form, "ok")

    releaser._locator = _StubLocator()
    # 真实环境用 OCR 读表单凭证号；测试里直接返回本票号（另有单独断言覆盖不一致的情况）
    releaser._read_form_voucher_ocr = lambda _f: "PUR-2026-018804"  # type: ignore[method-assign]
    # 真实环境发 Alt+L；测试里改成点假 ERP 的 Post to Ledgers 区域，不往真桌面发按键
    releaser._send_post_hotkey = lambda: releaser._erp.click(1030, 994)  # type: ignore[union-attr]
    releaser._read_erp_snapshot = lambda _f, _e: snap  # type: ignore[method-assign]

    res = releaser.release_one(exp)
    assert res.overall_status == "已发布"
    assert res.released is True
    assert form.released is True
    assert form.open is False
    assert not closed_by_back  # 发布成功后走右上角 X 关闭，不走 Back

    # 表单弹过「未经处理的异常」框（FORM_RELOAD）→ 不读不发布，Back 放弃本单后重开；连续失败则放弃本票
    form.open, form.released = True, False
    clicks.clear()
    discarded: list[bool] = []
    fake = releaser._erp
    fake.FORM_RELOAD = True
    fake.discard_form = lambda _f: discarded.append(True) or True
    fake.dismiss_exception_dialogs = lambda: setattr(fake, "FORM_RELOAD", True) or 1
    bad = releaser.release_one(exp)
    assert bad.overall_status == "失败" and bad.released is False
    assert len(discarded) == 2  # 每次都用 Back 放弃
    assert not closed_by_back  # 绝不用 close_form(WM_CLOSE)
    assert not any(950 <= x <= 1120 and y >= 960 for x, y in clicks)  # 没点 Post to Ledgers
    fake.FORM_RELOAD = False
    del fake.dismiss_exception_dialogs

    # ERP 凭证日期不在目标月份（例如刚录入未确认的 11 月票）→ 不发布、Back 退出、带暂停标记
    from quickdice_release.erp_releaser import NON_TARGET_MONTH_MARK
    form.open, form.released = True, False
    clicks.clear()
    discarded.clear()
    releaser.cfg.target_month = "2026-10"
    import dataclasses
    nov_snap = dataclasses.replace(snap, voucher_date="05-Nov-2026")
    releaser._read_erp_snapshot = lambda _f, _e: nov_snap  # type: ignore[method-assign]
    nov = releaser.release_one(exp)
    assert nov.released is False and NON_TARGET_MONTH_MARK in nov.error
    assert len(discarded) == 1
    assert not any(950 <= x <= 1120 and y >= 960 for x, y in clicks)  # 没点 Post to Ledgers

    # 早于目标月份（9 月）的凭证不暂停整批：照常核对，日期对不上 → 跳过不发布，但没有暂停标记
    form.open, form.released = True, False
    clicks.clear()
    discarded.clear()
    sep_snap = dataclasses.replace(snap, voucher_date="30-Sep-2026")
    releaser._read_erp_snapshot = lambda _f, _e: sep_snap  # type: ignore[method-assign]
    sep = releaser.release_one(exp)
    assert sep.released is False and NON_TARGET_MONTH_MARK not in (sep.error or "")
    assert sep.overall_status == "核对不通过-未发布"
    assert not any(950 <= x <= 1120 and y >= 960 for x, y in clicks)
    releaser._read_erp_snapshot = lambda _f, _e: snap  # type: ignore[method-assign]

    # 打开的表单凭证号与本票不一致（例如上一张没关掉的表单）→ 不判断发布状态、不发布、Back 放弃并重开，最终失败
    form.open, form.released = True, True  # 模拟残留的「已发布」表单
    clicks.clear()
    discarded.clear()
    releaser._read_form_voucher_ocr = lambda _f: "PUR-2026-099999"  # type: ignore[method-assign]
    wrong = releaser.release_one(exp)
    assert wrong.overall_status == "失败" and wrong.released is False and not wrong.already_released
    assert len(discarded) == 2
    assert not any(x >= 1880 and y <= 40 for x, y in clicks)  # 没把别的票当「已发布」点 X
    releaser._read_form_voucher_ocr = lambda _f: "PUR-2026-018804"  # type: ignore[method-assign]
    form.released = False

    # 验证 DOCX 报告与台账持久化
    ledger = ReleaseLedger(tmp_path)
    ledger.record(res)
    assert ledger.is_released("PUR-2026-018804")

    save_expected_list([exp], tmp_path)
    assert len(load_expected_list(tmp_path)) == 1
    save_results_map({"PUR-2026-018804": res}, tmp_path)
    assert load_results_map(tmp_path)["PUR-2026-018804"].overall_status == "已发布"

    docx = generate_release_docx_report([res, nov], tmp_path / "report.docx")
    assert docx.is_file()
    with zipfile.ZipFile(docx, "r") as zf:
        xml_text = zf.read("word/document.xml").decode("utf-8")
        assert "PUR-2026-018804" in xml_text
        assert "已发布" in xml_text
        # 未发布清单：凭证号 + 发票号 + 备注（哪里不对）
        assert "未发布清单" in xml_text
        assert NON_TARGET_MONTH_MARK in xml_text

    from quickdice_release.report_docx import problem_note
    from quickdice_release.models import CheckItem, CheckStatus as _CS
    bad = ReleaseResult(
        voucher_no="PUR-2026-000001",
        invoice_no="INV-1",
        pdf_path="x.pdf",
        overall_status="核对不通过-未发布",
        checks=[CheckItem("due_date", "6. Due Date（到期日期）", "2026-10-01", "", _CS.MISSING, "ERP 日期为空")],
    )
    note = problem_note(bad)
    assert "6. Due Date" in note and "原发票=2026-10-01" in note and "ERP=空" in note

    # 验证配置读写
    cfg.voucher_prefix = "PUR-2026-"
    save_config(cfg, tmp_path)
    assert load_config(tmp_path).voucher_prefix == "PUR-2026-"


def test_fix_day_month_swap_uses_filename_date():
    from quickdice_release.expected import fix_day_month_swap
    name = "PUR-2026-019640=1011=SN26_0738_00313.pdf"
    assert fix_day_month_swap("2026-11-10", name) == "2026-10-11"
    assert fix_day_month_swap("2026-10-11", name) == "2026-10-11"
    assert fix_day_month_swap("2026-10-09", name) == "2026-10-09"
    assert fix_day_month_swap("2026-11-10", "no-date.pdf") == "2026-11-10"


def test_recheck_swapped_dates_recomputes_five_dates():
    from quickdice_release.expected import recheck_swapped_dates
    from quickdice_release.models import InvoiceExpected
    from types import SimpleNamespace
    cfg = SimpleNamespace(target_month="2026-10", reporting_period="monthly")
    e = InvoiceExpected(pdf_path="", filename="PUR-2026-019640=1011=SN26_0738_00313.pdf", invoice_date="2026-11-10",
                        voucher_date="2026-10-01", supply_date="2026-10-01",
                        effective_date="2026-11-10", due_date="2026-11-10")
    assert recheck_swapped_dates(e, cfg) is True
    assert (e.voucher_date, e.invoice_date, e.supply_date, e.effective_date, e.due_date) == ("2026-10-11",) * 5
    assert recheck_swapped_dates(e, cfg) is False


def test_ensure_purchase_details_tab_switches_back_or_raises(monkeypatch):
    import pytest
    from quickdice_release import erp_releaser as m

    class _Erp:
        def __init__(self, stuck):
            self.on_other, self.stuck, self.clicks = True, stuck, []
        def _other_details_active(self, _f):
            return self.on_other
        def activate(self, *_a, **_k):
            pass
        def click(self, x, y, *_a):
            self.clicks.append((x, y))
            if not self.stuck:
                self.on_other = False

    monkeypatch.setattr(m.time, "sleep", lambda *_a: None)
    r = m.ErpReleaser.__new__(m.ErpReleaser)
    r.log = lambda *_a: None
    r._erp = _Erp(stuck=False)
    r._ensure_purchase_details_tab(object())
    assert r._erp.clicks == [m.PURCHASE_DETAILS_TAB] and r._erp.on_other is False
    r._erp = _Erp(stuck=True)
    with pytest.raises(RuntimeError):
        r._ensure_purchase_details_tab(object())


def test_erp_entry_win32gui_gettext_is_message_free():
    import types
    from quickdice_release import bridge
    fake_real = types.SimpleNamespace(GetWindowText=lambda h: "SENT-MESSAGE", IsWindow=lambda h: 7)
    mod = types.SimpleNamespace(win32gui=fake_real)
    bridge._install_safe_win32gui(mod)
    assert mod.win32gui.IsWindow(1) == 7                     # 其他函数原样转发
    assert mod.win32gui.GetWindowText(0) == ""               # 读文字走 InternalGetWindowText，不发消息
    bridge._install_safe_win32gui(mod)                        # 重复安装不叠加
    assert mod.win32gui._real is fake_real


def test_invoice_no_lookalike_glyphs_match_but_real_differences_block():
    from quickdice_release.comparator import _glyph_key, GLYPH_NOTE
    assert _glyph_key("TFI1205") == _glyph_key("TF11205")
    assert _glyph_key("PMC/S1000115") == _glyph_key("PMC/SI000115")
    assert _glyph_key("INV-0O12") == _glyph_key("inv0012")
    assert _glyph_key("S20261007-349") == _glyph_key("520261007-349")
    assert _glyph_key("00521579840") != _glyph_key("180521579840")   # 多出前缀仍拦截
    assert _glyph_key("AJMS2790") != _glyph_key("AJMS2793")          # 真不同数字仍拦截
    assert _glyph_key("CS-ASB-2026-29") != _glyph_key("C3-ASB-2026-29")  # S/3 不算形近
    assert "形近" in GLYPH_NOTE

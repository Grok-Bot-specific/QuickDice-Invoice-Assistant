"""检票写回 ERP 的安全测试（P0）：只改允许的字段；改完回读；不一致不保存。

用假 ERP 模拟真机行为（2026-12-02 实测）：
- 新表单会停在上一张票的页签；两页日期框坐标重叠；
- 改成本中心或凭证日期后，ERP 把到期日期重算成「凭证日期 + 30 天」。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from quickdice_inspect import erp_inspector as mod
from quickdice_inspect.config import InspectConfig
from quickdice_inspect.erp_inspector import ErpInspector
from quickdice_inspect.models import CheckStatus, ErpSnapshot, InvoiceExpected, LineItemData

VNO = "PUR-2026-020188"
DATES = "voucher_date invoice_date supply_date effective_date due_date".split()


def _d(text: str) -> datetime:
    for fmt in ("%d-%b-%Y", "%d-%m-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    raise ValueError(text)


class FakeErp:
    VIEWER_CLOSE = (535, 992)
    # 页签 → [(字段, 左, 上, 右, 下)]
    BOXES = {
        "purchase": [("invoice_no", 40, 150, 320, 190), ("voucher_date", 338, 100, 568, 130),
                     ("invoice_date", 338, 150, 568, 190), ("supply_date", 338, 260, 568, 300)],
        "other": [("effective_date", 45, 100, 299, 130), ("due_date", 338, 100, 568, 130),
                  ("purchase_account", 640, 100, 1200, 130), ("cost_center", 640, 155, 1200, 190)],
    }

    def __init__(self, tab="purchase", **fields):
        self.tab = tab
        self.f = dict(invoice_no="000096", voucher_date="19-Oct-2026", invoice_date="19-Oct-2026",
                      supply_date="19-Oct-2026", effective_date="19-Oct-2026", due_date="19-Oct-2026",
                      purchase_account="Purchase of Materials", cost_center="DURMA PROJECT")
        self.f.update(fields)
        self.start = dict(self.f)
        self.calls: list[str] = []
        self.frozen: set[str] = set()      # 写不进去的字段
        self.tab_stuck = False
        self.focus = None
        self.clip = ""
        self.form = SimpleNamespace(rectangle=lambda: SimpleNamespace(left=0, top=0, right=1920, bottom=1008))
        self.form_open = True
        self.keys = SimpleNamespace(chord=self._chord, tap=lambda *_a, **_k: None)

    # ---- 页签与读写
    def _at(self, x, y):
        return next((n for n, l, t, r, b in self.BOXES[self.tab] if l <= x <= r and t <= y <= b), None)

    def select_form_tab(self, _form, name):
        if (name or "").strip().lower() != "other details" or self.tab_stuck:  # 与 erp_entry 一致：只认这个写法
            return False
        self.tab = "other"
        return True

    def _other_details_active(self, _form):
        return self.tab == "other"

    def click(self, x, y, *_a, **_k):
        if (x, y) == (106, 51):
            if not self.tab_stuck:
                self.tab = "purchase"
            return
        self.focus = self._at(x, y)

    def paste(self, value):
        self.clip = value

    def _chord(self, *keys, **_k):
        if keys == ("ctrl", "v") and self.focus:
            self._write(self.focus, self.clip)

    def _write(self, name, value):
        assert name, "写到了没有输入框的位置"
        if name in self.frozen:
            return
        self.f[name] = _d(value).strftime("%d-%b-%Y") if name.endswith("_date") else value
        if name in ("cost_center", "voucher_date"):  # ERP 自动重算到期日期
            self.f["due_date"] = (_d(self.f["voucher_date"]) + timedelta(days=30)).strftime("%d-%b-%Y")

    def read_near(self, _form, x, y):
        return self.f.get(self._at(x, y), "")

    read_date = read_near

    def set_date(self, _form, x, y, value, expect, step, **_k):
        self._write(self._at(x, y), value)
        if self.read_date(None, x, y) != expect:
            raise RuntimeError(f"{step} 回读不一致")

    def set_field(self, _form, x, y, value, step, **_k):
        self._write(self._at(x, y), value)

    @staticmethod
    def _same_date(text, value):
        return _d(text).date() == value.date()

    # ---- 其余用到的接口
    def find(self, title):
        return self.form if "Edit Form" in title and self.form_open else None

    def windows(self):
        return []

    def activate(self, *_a, **_k):
        pass

    def handle_dialogs(self, *_a):
        return []

    def read_voucher_no(self, _form):
        return VNO

    def read_supplier_code(self, _form):
        return "L02770"

    def save_voucher(self, _form, voucher_no=""):
        self.calls.append("save")
        self.form_open = False

    def discard_form(self, _form):
        self.calls.append("back")
        self.form_open = False
        return True

    def changed(self):
        return {k for k in self.f if self.f[k] != self.start[k]}


class _Bridge:
    def __init__(self, erp):
        self.erp = erp

    def import_module(self, name):
        return self.erp if name == "erp_entry" else None

    def ensure_company_env(self):
        return "2"


def _expected(**kw):
    base = dict(pdf_path=f"C:/x/{VNO}=1019=000096.pdf", filename=f"{VNO}=1019=000096.pdf", voucher_no=VNO,
                invoice_no="000096", cost_center="Alpha Project", recognized=True, supplier_code="L02770")
    base.update({k: "2026-10-19" for k in DATES})
    base.update(kw)
    return InvoiceExpected(**base)


def _run(monkeypatch, erp, fix_only, expected=None, **cfg):
    """走完整的 inspect_one：开票 → 读取 → 核对 → 修正 → 保存或放弃。只把找票和读附件换掉。"""
    monkeypatch.setattr(mod, "ErpVoucherLocator",
                        lambda *_a, **_k: SimpleNamespace(open_voucher=lambda _v: SimpleNamespace(ok=True, form_window=erp.form, message="")))
    monkeypatch.setattr(mod, "dismiss_erp_popups", lambda *_a, **_k: [])
    monkeypatch.setattr(mod, "read_erp_bottom_totals_from_screen", lambda *_a: ("39371.40", "5905.71", "45277.11"))
    insp = ErpInspector(InspectConfig(mode="audit_and_fix", fix_only=list(fix_only), **cfg), _Bridge(erp))
    insp._read_supplier_details = lambda _f: ErpSnapshot().supplier_details
    insp._read_attachment_invoice_no = lambda _f, **_k: (True, "000096")
    insp.reuploads = []
    insp._reupload_lines = lambda *_a, **_k: insp.reuploads.append(1) or True
    return insp.inspect_one(expected or _expected()), insp


@pytest.mark.parametrize("tab", ["purchase", "other"])
def test_cost_center_fix_changes_only_cost_center(monkeypatch, tab):
    """020188 的原案：改成本中心后，到期日期必须还是原来的 19-Oct。"""
    erp = FakeErp(tab=tab)
    res, insp = _run(monkeypatch, erp, ["cost_center"])
    assert erp.changed() == {"cost_center"}
    assert erp.f["due_date"] == "19-Oct-2026"
    assert erp.calls == ["save"] and res.saved_to_erp
    assert not insp.reuploads
    assert any("到期日期已复原" in a for a in res.actions_taken)


def test_form_left_on_other_tab_is_not_misread(monkeypatch):
    """表单停在第二页时，凭证日期不能读成到期日期。"""
    erp = FakeErp(tab="other", due_date="18-Nov-2026")
    res, _ = _run(monkeypatch, erp, ["attachment"])
    got = {c.key: c for c in res.checks}
    assert got["voucher_date"].status == CheckStatus.MATCH
    assert got["due_date"].actual == "18-Nov-2026" and got["due_date"].status != CheckStatus.MATCH
    assert erp.changed() == set() and "save" not in erp.calls


def test_header_date_fix_keeps_due_date(monkeypatch):
    """020059 的原案：只改表头日期，ERP 也会推后到期日期，同样要改回。"""
    erp = FakeErp(voucher_date="29-Oct-2026")
    _run(monkeypatch, erp, ["cost_center", *DATES], _expected(cost_center="DURMA PROJECT"), check_cost_center=True)
    assert erp.changed() == {"voucher_date"}
    assert (erp.f["voucher_date"], erp.f["due_date"]) == ("19-Oct-2026", "19-Oct-2026")
    assert erp.calls == ["save"]


def test_020059_case_form_on_other_tab_only_invoice_date_wrong(monkeypatch):
    """表单停在第二页、只有发票日期录错：旧代码会把凭证日期误判成错的再写一遍，到期日期跟着被推后。"""
    erp = FakeErp(tab="other", voucher_date="01-Oct-2026", supply_date="01-Oct-2026", invoice_date="29-Oct-2026",
                  effective_date="29-Sep-2026", due_date="29-Sep-2026")
    exp = _expected(filename=f"{VNO}=0929=000096.pdf", cost_center="DURMA PROJECT", voucher_date="2026-10-01",
                    supply_date="2026-10-01", invoice_date="2026-09-29", effective_date="2026-09-29", due_date="2026-09-29")
    _run(monkeypatch, erp, ["cost_center", *DATES], exp)
    assert erp.changed() == {"invoice_date"} and erp.f["invoice_date"] == "29-Sep-2026"

def test_wrong_due_date_is_left_alone_when_not_allowed(monkeypatch):
    """没允许改到期日期时，哪怕它本来就不对，也原样保留，只记录差异。"""
    erp = FakeErp(due_date="25-Oct-2026")
    _run(monkeypatch, erp, ["cost_center"])
    assert erp.changed() == {"cost_center"} and erp.f["due_date"] == "25-Oct-2026"


def test_untrusted_dates_are_never_written(monkeypatch):
    """标准答案的日期和文件名月日对不上（多半是 AI 读错）：不改日期，到期日期保持原值。"""
    erp = FakeErp()
    bad = _expected(**{k: "2026-05-05" for k in DATES})
    _run(monkeypatch, erp, ["cost_center", *DATES], bad)
    assert erp.changed() == {"cost_center"}


@pytest.mark.parametrize("frozen,fix_only", [("cost_center", ["cost_center"]), ("due_date", ["cost_center"]),
                                              ("invoice_date", DATES)])
def test_readback_mismatch_never_saves(monkeypatch, frozen, fix_only):
    """写不进去、回读不对：整票放弃，绝不保存。"""
    erp = FakeErp(invoice_date="29-Oct-2026")
    erp.frozen = {frozen}
    if frozen == "due_date":  # ERP 重算照常发生，但改不回来
        orig = erp._write

        def write(name, value):
            if name == "due_date":
                return
            erp.frozen = set()
            orig(name, value)
        erp._write = write
    res, _ = _run(monkeypatch, erp, fix_only)
    assert erp.calls == ["back"] and not res.saved_to_erp and res.overall_status == "失败"


def test_tab_switch_failure_never_saves(monkeypatch):
    erp = FakeErp()
    erp.tab_stuck = True
    res, _ = _run(monkeypatch, erp, ["cost_center"])
    assert erp.changed() == set() and erp.calls == ["back"] and res.overall_status == "失败"


def test_wrong_voucher_is_left_untouched(monkeypatch):
    erp = FakeErp()
    erp.read_voucher_no = lambda _f: "PUR-2026-099999"
    res, _ = _run(monkeypatch, erp, ["cost_center"])
    assert erp.changed() == set() and erp.calls == ["back"] and "错误凭证" in res.error


def test_unreadable_lines_never_trigger_clear_and_reupload(monkeypatch):
    """AI 没读出明细（例如接口余额不足）≠ 明细为空：默认纠错模式下也绝不清空重传。"""
    erp = FakeErp(cost_center="Alpha Project")
    exp = _expected(lines=[LineItemData(row_no=1, description="Pipe", qty="1", unit_price="39371.40")],
                    amount_total="39371.40", vat_total="5905.71", grand_total="45277.11")
    res, insp = _run(monkeypatch, erp, [], exp)
    assert not insp.reuploads
    assert next(c for c in res.checks if c.key == "line_items").status == CheckStatus.NEEDS_MANUAL


@pytest.mark.parametrize("amount,empty", [("0.00", True), ("0", True), ("39,371.40", False), ("", False)])
def test_lines_count_as_empty_only_when_amount_is_zero(amount, empty):
    assert ErpInspector._erp_lines_really_empty(ErpSnapshot(amount_total=amount)) is empty


def test_unclosed_form_is_not_reported_saved(monkeypatch):
    """发了保存但表单一直没关：没法确认，不能报已保存。"""
    erp = FakeErp()
    erp.save_voucher = lambda _f, voucher_no="": erp.calls.append("save")
    res, _ = _run(monkeypatch, erp, ["cost_center"])
    assert not res.saved_to_erp and "需人工" in res.overall_status

"""发布的过账闸门测试（P0）：过账不可撤回，任何一项不对都绝不能点 Post to Ledgers；点过之后绝不点 Back。"""
from __future__ import annotations

import dataclasses
import sys
from types import SimpleNamespace

import pytest

from quickdice_release import ai_reader
from quickdice_release.bridge import QuickDiceBridge
from quickdice_release.comparator import all_checks_passed, compare_release_invoice
from quickdice_release.config import ReleaseConfig
from quickdice_release.erp_locator import LocateResult
from quickdice_release.erp_releaser import ErpReleaser
from test_release_core import _FakeForm, _make_matching_pair

VNO = "PUR-2026-018804"


class _Erp:
    def __init__(self, form):
        self.form, self.back, self.clicks = form, 0, []

    def find(self, title):
        return self.form if "VAT Purchase Edit Form" in title and self.form.open else None

    def windows(self):
        return []

    def activate(self, *_a, **_k):
        pass

    def click(self, x, y, *_a, **_k):
        self.clicks.append((x, y))
        if x >= 1880 and y <= 40:
            self.form.open = False

    def read_voucher_no(self, _f):
        return VNO

    def discard_form(self, _f):
        self.back += 1
        return True

    def close_form(self, _f):
        raise AssertionError("绝不能用 close_form（WM_CLOSE 会被 ERP 当成保存）")


@pytest.fixture
def rig(tmp_path):
    """返回 (releaser, erp, 过账次数列表, 标准答案, ERP 读数)。过账换成记账，不真的触发。"""
    form = _FakeForm(released=False)
    erp = _Erp(form)
    r = ErpReleaser(ReleaseConfig(output_dir=str(tmp_path), minimize_ribbon=False, widen_voucher_col=False),
                    QuickDiceBridge(tmp_path), erp_override=erp)
    exp, snap = _make_matching_pair()
    posts: list[str] = []
    r._locator = SimpleNamespace(open_voucher=lambda v: LocateResult(True, v, form, "ok"))
    r._read_form_voucher_ocr = lambda _f: VNO
    r._read_erp_snapshot = lambda _f, _e: snap

    def post(_form, vno, **_k):
        posts.append(vno)
        r._post_clicked = True
        return True, ["posted"], ""
    r._post_to_ledgers = post
    return SimpleNamespace(r=r, erp=erp, posts=posts, exp=exp, snap=snap, form=form)


def test_all_nine_match_posts_once(rig):
    """先证明这套夹具真的会走到过账，否则下面的「没过账」都没有意义。"""
    res = rig.r.release_one(rig.exp)
    assert rig.posts == [VNO] and res.released and rig.erp.back == 0


@pytest.mark.parametrize("field,value", [
    ("invoice_no", "RN2026-999999"), ("invoice_no", ""),
    ("voucher_date", "05-Oct-2026"), ("invoice_date", "05-Oct-2026"), ("supply_date", "05-Oct-2026"),
    ("effective_date", "05-Oct-2026"), ("due_date", "03-Nov-2026"), ("due_date", ""),
    ("purchase_account", "Wrong Account"), ("purchase_account", ""),
    ("cost_center", "Alpha Project"), ("cost_center", ""),
    ("attachment_invoice_no", "RN2026-999999"), ("attachment_invoice_no", ""), ("attachment_present", False),
])
def test_any_single_mismatch_never_posts(rig, field, value):
    setattr(rig.snap, field, value)
    res = rig.r.release_one(rig.exp)
    assert rig.posts == [] and not res.released
    assert res.overall_status == "核对不通过-未发布" and rig.erp.back == 1


def test_unrecognized_invoice_never_posts(rig):
    """原发票没识别出发票号：没有标准答案可比，也不能过账。"""
    rig.exp.invoice_no = ""
    assert not rig.r.release_one(rig.exp).released and rig.posts == []


@pytest.mark.parametrize("where", ["title", "ocr", "ocr_empty"])
def test_wrong_voucher_never_posts(rig, where):
    if where == "title":
        rig.erp.read_voucher_no = lambda _f: "PUR-2026-000001"
    else:
        rig.r._read_form_voucher_ocr = lambda _f: "" if where == "ocr_empty" else "PUR-2026-000001"
    res = rig.r.release_one(rig.exp)
    assert rig.posts == [] and not res.released and not res.already_released and rig.erp.back >= 1


def test_later_month_pauses_and_never_posts(rig):
    from quickdice_release.erp_releaser import NON_TARGET_MONTH_MARK
    rig.r.cfg.target_month = "2026-10"
    rig.snap.voucher_date = "05-Nov-2026"
    res = rig.r.release_one(rig.exp)
    assert rig.posts == [] and NON_TARGET_MONTH_MARK in res.error


def test_read_failure_before_post_goes_back(rig):
    def boom(_f, _e):
        raise RuntimeError("读取失败")
    rig.r._read_erp_snapshot = boom
    assert not rig.r.release_one(rig.exp).released
    assert rig.posts == [] and rig.erp.back == 1


@pytest.mark.parametrize("raises", [True, False])
def test_after_post_clicked_never_goes_back(rig, raises):
    """点过 Post to Ledgers 后出任何问题：保留现场，不点 Back、不点 X、不重试、不报成功。"""
    def post(_form, vno, **_k):
        rig.posts.append(vno)
        rig.r._post_clicked = True
        if raises:
            raise RuntimeError("点完之后断网")
        return False, [], "等待发布确认超时"
    rig.r._post_to_ledgers = post
    res = rig.r.release_one(rig.exp)
    assert rig.posts == [VNO], "绝不能重复过账"
    assert rig.erp.back == 0 and rig.form.open and not rig.erp.clicks
    assert res.overall_status == "发布异常" and not res.released


def test_already_posted_voucher_is_skipped(rig):
    rig.form.released = True
    res = rig.r.release_one(rig.exp)
    assert rig.posts == [] and res.already_released and rig.erp.back == 0


# ---------------------------------------------------------------- 核对规则（P1）
@pytest.mark.parametrize("exp,erp,ok", [
    ("0000716", "716", True), ("2,179", "2179", True), ("716", "7160", False), ("A0716", "A716", False), ("0", "00", False),
])
def test_leading_zero_rule(exp, erp, ok):
    e, s = _make_matching_pair()
    e.invoice_no, s.invoice_no, s.attachment_invoice_no = exp, erp, erp
    if (exp, erp) == ("0", "00"):
        assert not all_checks_passed(compare_release_invoice(e, s))
    else:
        assert all_checks_passed(compare_release_invoice(e, s)) is ok


def test_vat_number_is_never_taken_as_invoice_no():
    r = ErpReleaser.__new__(ErpReleaser)
    r.log = lambda *_a: None
    assert r._drop_vat_like("377255381800003", "6001001463") == ""
    assert r._drop_vat_like("6001001463", "6001001463") == "6001001463"


def test_overrides_replace_ai_misread_and_recompute_dates():
    from quickdice_release.expected import apply_expected_overrides
    e, _ = _make_matching_pair()
    cfg = ReleaseConfig(target_month="2026-10")
    assert apply_expected_overrides(e, cfg, {"PUR-2026-000001": {"invoice_no": "X"}}) == []
    assert apply_expected_overrides(e, cfg, {VNO: {"invoice_no": "CS31131126", "invoice_date": "2026-09-10"}})
    assert e.invoice_no == "CS31131126"
    assert (e.voucher_date, e.invoice_date, e.supply_date, e.effective_date, e.due_date) == (
        "2026-10-01", "2026-09-10", "2026-10-01", "2026-09-10", "2026-09-10")


# ---------------------------------------------------------------- 识别接口余额不足自动换模型（不联网）
def test_payment_error_switches_to_gemini_once(monkeypatch):
    monkeypatch.setattr(ai_reader, "_DEFAULT_BACKEND_UNPAYABLE", False)
    monkeypatch.setitem(sys.modules, "quickdice", SimpleNamespace(vision=None))
    monkeypatch.setitem(sys.modules, "quickdice.vision", SimpleNamespace(deepseek=None))
    monkeypatch.setitem(sys.modules, "quickdice.vision.deepseek", SimpleNamespace(from_gemini=lambda b, _m: b))

    def broke(*_a):
        raise RuntimeError("http_402")
    gemini = dict(provider_kind="gemini", provider=SimpleNamespace(generate=lambda *_a: ({"invoice_no": "1"}, {})), model="gemini-2.5-flash", key="k")
    monkeypatch.setattr(ai_reader, "_select_vision_backend", lambda *_a, **_k: gemini)
    deepseek = dict(gemini, provider_kind="deepseek", provider=SimpleNamespace(generate=broke), model="deepseek-flash")
    data, used = ai_reader._call_vision_json(None, [], backend=deepseek)
    assert data == {"invoice_no": "1"} and used["provider_kind"] == "gemini"
    # 换过之后 Gemini 也没钱：直接报错，不能无限重试
    gemini["provider"] = SimpleNamespace(generate=broke)
    with pytest.raises(RuntimeError):
        ai_reader._call_vision_json(None, [], backend=deepseek)


# ---------------------------------------------------------------- 录票项目缺失时不崩（P1）
def test_bridge_survives_missing_project(tmp_path, monkeypatch):
    monkeypatch.delenv("QUICKDICE_COMPANY_ID", raising=False)
    b = QuickDiceBridge(tmp_path / "不存在", tmp_path / "也不存在")
    assert b.load_entry_data() == {} and b.company_ids() == [] and b.find_shared_pdf_cache("abc") is None
    r = ErpReleaser(ReleaseConfig(output_dir=str(tmp_path)), SimpleNamespace(import_module=lambda _n: None))
    res = r.release_one(_make_matching_pair()[0])
    assert res.overall_status == "失败" and "erp_entry" in res.error


def test_company_id_follows_env_then_database(tmp_path, monkeypatch):
    import sqlite3
    (tmp_path / "data").mkdir()
    con = sqlite3.connect(tmp_path / "data" / "quickdice.sqlite3")
    con.execute("CREATE TABLE companies(id INTEGER)")
    con.executemany("INSERT INTO companies VALUES (?)", [(7,), (9,)])
    con.commit()
    con.close()
    b = QuickDiceBridge(tmp_path)
    b.import_module = lambda _n: None
    monkeypatch.delenv("QUICKDICE_COMPANY_ID", raising=False)
    assert b.default_company_id() == "7"
    monkeypatch.setenv("QUICKDICE_COMPANY_ID", "9")
    assert b.default_company_id() == "9"


def test_robust_find_ignores_detail_register_and_exception_box(monkeypatch):
    import win32gui
    from quickdice_release import bridge
    titles = {1: "VAT Purchase Register with Details", 2: "VAT Purchase Edit Form //", 3: "VAT Purchase Edit Form // 真表单", 4: "VAT Purchase Register"}
    monkeypatch.setattr(win32gui, "EnumWindows", lambda cb, acc: [cb(h, acc) for h in titles])
    monkeypatch.setattr(win32gui, "IsWindowVisible", lambda _h: True)
    monkeypatch.setattr(bridge, "_safe_text", lambda h: titles[h])
    erp = SimpleNamespace(find=lambda _p: None, HwndWrapper=lambda h: h, _is_exception_dialog=lambda h: h == 2)
    bridge._install_robust_find(erp)
    assert erp.find("VAT Purchase Register") == 4
    assert erp.find("VAT Purchase Edit Form") == 3
    assert erp.find("Document Viewer") is None


def test_main_window_smoke(tmp_path):
    from quickdice_release.app import main
    assert main(["--config-dir", str(tmp_path), "--smoke-test"]) == 0


# ---------------------------------------------------------------- 客户首次安装：全部空白
def test_first_run_is_blank(tmp_path, monkeypatch):
    """2026-12-03 用户要求：客户首装时路径、前缀、账号都是空的，不带开发电脑上的任何值。"""
    from PySide6.QtWidgets import QApplication, QComboBox, QLineEdit
    from quickdice_release.config import load_config
    from quickdice_release.ui import window

    QApplication.instance() or QApplication([])
    cfg = load_config(tmp_path)
    cfg_texts = [k for k, v in vars(cfg).items() if isinstance(v, str) and v and k not in ("reporting_period", "mode")]
    assert cfg_texts == []
    win = window.ReleaseMainWindow(config_dir=tmp_path)
    filled = [w.text() for w in win.findChildren(QLineEdit) if w.text() and not isinstance(w.parent(), QComboBox)]
    hints = [w.placeholderText() for w in win.findChildren(QLineEdit) if ":\\" in w.placeholderText() or ":/" in w.placeholderText()]
    assert filled == [] and hints == []
    win.close()
    # 留空也能正常工作：自动用程序自己的 output、同一文件夹里的录票程序
    assert cfg.resolved_output_dir().name == "output" and cfg.resolved_reuse_project().name == "QuickDice-AI-Project"


def test_blank_prefix_never_guesses_the_year():
    from quickdice_release.voucher_parser import parse_invoice_filename
    assert parse_invoice_filename("012356=1011=INV-1").voucher_no == ""
    assert parse_invoice_filename("035659 INV-3").voucher_no == ""
    assert parse_invoice_filename("035659 INV-3", "PUR-2027").voucher_no == "PUR-2027-035659"
    assert parse_invoice_filename("PUR-2027-012356=1011=INV-1").voucher_no == "PUR-2027-012356"


def test_erp_password_is_never_stored_as_plain_text(tmp_path):
    """ERP 密码加密保存；旧配置里的明文读到就换成加密的，值不变。"""
    import json
    from quickdice_release.config import config_file, load_config, save_config, ReleaseConfig
    f = config_file(tmp_path)
    save_config(ReleaseConfig(erp_password="假密码abc"), tmp_path)
    assert "假密码abc" not in f.read_text(encoding="utf-8") and load_config(tmp_path).erp_password == "假密码abc"
    f.write_text(json.dumps({"erp_password": "old-plain", "target_month": "2026-11"}), encoding="utf-8")
    cfg = load_config(tmp_path)
    assert (cfg.erp_password, cfg.target_month) == ("old-plain", "2026-11")
    assert "old-plain" not in f.read_text(encoding="utf-8") and load_config(tmp_path).erp_password == "old-plain"


def test_wrong_screen_blocks_start(tmp_path, monkeypatch):
    """屏幕分辨率 / 缩放不对会点错按钮：提示并且不开工。"""
    from types import SimpleNamespace
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QTableWidgetItem
    from quickdice_release.ui import window
    QApplication.instance() or QApplication([])
    win = window.ReleaseMainWindow(config_dir=tmp_path)
    shown = []
    monkeypatch.setattr(window.QuickDiceBridge, "screen_problem", lambda _s: "缩放 100%，请改成 125%")
    monkeypatch.setattr(window.QMessageBox, "warning", lambda _p, title, text: shown.append(text))
    monkeypatch.setattr(window, "ReleaseWorker", lambda *_a: (_ for _ in ()).throw(AssertionError("不该开工")))
    win.expected_items = [SimpleNamespace(voucher_no="PUR-2026-000001", filename="a.pdf")]
    win.tbl_invoices.setRowCount(1)
    item = QTableWidgetItem()
    item.setCheckState(Qt.CheckState.Checked)
    win.tbl_invoices.setItem(0, 0, item)
    win._on_start()
    assert shown == ["缩放 100%，请改成 125%"]
    win.close()


def test_restart_erp_never_opens_our_launcher(tmp_path):
    """重启 ERP 只用 ERP 自己的入口，不按名字猜（启动器名字里也有 QuickDice，用户还可能改名）。"""
    import pythoncom
    from win32com.shell import shell
    from quickdice_release.network_guard import erp_shortcuts

    def link(name, target):
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(b"")
        pythoncom.CoInitialize()
        k = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink)
        k.SetPath(str(target))
        k.QueryInterface(pythoncom.IID_IPersistFile).Save(str(tmp_path / name), 0)
    link("QuickDice ERP 自动化助手.lnk", tmp_path / "app" / "QuickDice ERP 自动化助手.exe")
    assert erp_shortcuts([tmp_path]) == []
    link("公司系统.lnk", tmp_path / "erp" / "ERP.exe")
    (tmp_path / "QuickDice ERP Solutions.appref-ms").write_text("x")
    assert [p.name for p in erp_shortcuts([tmp_path])] == ["QuickDice ERP Solutions.appref-ms", "公司系统.lnk"]


def test_register_month_follows_setting():
    from quickdice_release.network_guard import target_month_range
    assert target_month_range("2026-11") == ("01-11-2026", "30-11-2026")
    assert target_month_range("2028-02") == ("01-02-2028", "29-02-2028")
    assert target_month_range("")[0].startswith("01-")

"""2026-12-03 通宵录票暴露的问题：保存没生效、数据没带规则、读明细换模型。全部离线，不碰 ERP、不调模型。"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
OK = "VAT Purchase Details updated Successfully."


@pytest.fixture
def erp(monkeypatch):
    import erp_entry
    clock = SimpleNamespace(t=1000.0)
    monkeypatch.setattr(erp_entry, "time", SimpleNamespace(
        time=lambda: clock.t, sleep=lambda s: setattr(clock, "t", clock.t + s), strftime=lambda *_a: ""))
    monkeypatch.setattr(erp_entry, "log", lambda *_a: None)
    monkeypatch.setattr(erp_entry, "drain_dialogs", lambda *_a: [])
    st = SimpleNamespace(open=True, sent=0, back=0, reply=lambda n: [])

    def send(_f, _v=""):
        st.sent += 1
        r = st.reply(st.sent)
        if r == "close":
            st.open = False
            return [OK]
        return r
    monkeypatch.setattr(erp_entry, "save_voucher", send)
    monkeypatch.setattr(erp_entry, "find", lambda _t: object() if st.open else None)
    monkeypatch.setattr(erp_entry, "discard_form", lambda _f: setattr(st, "back", st.back + 1) or True)
    st.mod = erp_entry
    return st


def test_lost_ctrl_s_is_resent(erp):
    """第一次 Ctrl+S 没反应：重发，表单关闭才算成功。"""
    erp.reply = lambda n: "close"
    assert erp.mod.wait_saved(object(), "PUR-1", []) and erp.sent == 1 and erp.back == 0


def test_never_confirmed_is_never_success(erp):
    """一直没有「更新成功」提示、表单也不关：绝不能报成功，也不能点 Back（会丢单）。"""
    assert not erp.mod.wait_saved(object(), "PUR-1", []) and erp.sent == 2 and erp.back == 0


def test_confirmed_but_form_stays(erp):
    """ERP 明确提示成功但表单没关：收掉表单，算成功，不重发。"""
    assert erp.mod.wait_saved(object(), "PUR-1", [OK]) and erp.sent == 0 and erp.back == 1


def test_upload_popup_is_not_save_confirmation(erp):
    assert not erp.mod.save_confirmed(["Stock List has been Updated to VAT Purchase Voucher Successfully.", "File Attached and Saved Successfully"])


def test_entry_never_reads_erp_database_login():
    """不许从 ERP 配置里取数据库账号直连库。"""
    s = (ROOT / "scripts/erp_entry.py").read_text(encoding="utf-8")
    assert "pyodbc" not in s and "ERP.exe.config" not in s


def test_stale_entry_data_is_blocked(tmp_path, monkeypatch):
    import batch_entry
    from quickdice import paths
    monkeypatch.setattr(paths, "DATA_DIR", tmp_path)
    con = sqlite3.connect(tmp_path / "quickdice.sqlite3")
    con.execute("create table companies(id integer, name text, config text)")
    con.execute("create table stock_rules(company_id integer, name text, enabled integer, replacement text)")
    con.execute("insert into companies values(2,'甲公司',?)", (json.dumps({"period": "月报", "target_month": "2026-11"}),))
    con.executemany("insert into stock_rules values(2,?,?,?)", [("Goods", 0, "Material"), ("Material", 1, "")])
    con.commit()
    con.close()
    good = {"lines": [{"stock_group": "Material"}], "voucher_date": "2026-11-01"}
    f = lambda **k: batch_entry.stale_data_reason({"A": {**good, **k}}, ["A"], "甲公司")
    assert f() == ""
    assert "Stock Group" in f(lines=[{"stock_group": "Goods"}])
    assert "申报月份" in f(voucher_date="2026-10-31")


def test_lines_reader_falls_back_but_does_not_hide_key_errors(monkeypatch):
    import erp_entry
    from quickdice.vision import gemini
    calls = []
    monkeypatch.setattr(erp_entry, "time", SimpleNamespace(sleep=lambda _s: None))
    monkeypatch.setattr(erp_entry, "log", lambda *_a: None)

    def generate(_self, model, _body, _key):
        calls.append(model)
        if model == "gemini-2.5-flash":
            raise RuntimeError("http_503")
        return {"lines": [1]}, {}
    monkeypatch.setattr(gemini.GeminiProvider, "generate", generate)
    run = lambda: erp_entry._generate_lines_payload(selected={"provider": "gemini", "model": "gemini-2.5-flash"}, key="k", body={}, company="2", data_dir=".")
    assert run() == {"lines": [1]} and calls[-1] == "gemini-flash-lite-latest" and calls.count("gemini-2.5-flash") == 4
    monkeypatch.setattr(gemini.GeminiProvider, "generate", lambda *_a: (_ for _ in ()).throw(RuntimeError("http_401")))
    with pytest.raises(RuntimeError, match="401"):
        run()


# ---------------------------------------------------------------- 单位绝不留空
def test_unit_is_never_blank(tmp_path, monkeypatch):
    from quickdice.erp import units

    def broke(*_a, **_k):
        raise RuntimeError("http_402")
    rows = lambda: [{"description": "Ruma- Salaries"}, {"description": "Loader rental fee"}, {"description": "Crane", "unit": "Hour"}]
    monkeypatch.setattr(units, "infer", broke)
    monkeypatch.setattr(units, "_infer_gemini", lambda x, _c="": ["KG"] + [""] * (len(x) - 1))
    a = rows()
    units.fill(a, register_file=tmp_path / "r.json")
    assert [x["unit"] for x in a] == ["KG", "LOT", "Hour"]           # Gemini 给的 / 保底 / 票面原样
    monkeypatch.setattr(units, "_infer_gemini", broke)
    b = [{"description": "Washed sand"}, {"description": "Excavator rental"}]
    units.fill(b, register_file=tmp_path / "r2.json")
    assert [x["unit"] for x in b] == ["PCS", "LOT"] and not (tmp_path / "r2.json").exists()   # 保底值不进登记表

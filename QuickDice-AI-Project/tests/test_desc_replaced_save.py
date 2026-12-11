"""R-104（用户 2026-12-06 选 A）：重建 3 轮后只剩描述被 ERP 换掉 → 照样保存、标需核对，不跳票。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import erp_entry as e  # noqa: E402

WANT = [{"code": "A1", "description": "Cement bag 50kg", "unit": "BAG", "quantity": "2", "unit_price": "10"},
        {"code": "B2", "description": "Steel rebar 12mm", "unit": "PC", "quantity": "5", "unit_price": "3"}]
ENTRY = {"invoice_no": "T1", "lines": WANT}


def _run(monkeypatch, rows):
    uploads = []
    monkeypatch.setattr(e, "read_lines_by_ai", lambda form, invoice="", expected=None: [dict(r) for r in rows])
    monkeypatch.setattr(e, "read_form_lines", lambda form: None)
    monkeypatch.setattr(e, "rebuild_lines", lambda form, entry, **k: uploads.append(k) or form)
    monkeypatch.setattr(e.time, "sleep", lambda s: None)
    monkeypatch.setattr(e, "log", lambda *a, **k: None)
    return e.verify_uploaded_lines("F", ENTRY, rows=[dict(r) for r in rows]), uploads


def test_description_only_problems():
    assert e.description_only(["第2行 Description 被替换（相似度 0.53）"])
    assert not e.description_only(["第2行 Description 被替换（相似度 0.53）", "第1行 Code：ERP 为空 票面='A1'"])
    assert not e.description_only(["明细行数 1 ≠ 票面 2"])
    assert not e.description_only([])


def test_desc_replaced_after_rounds_is_kept_for_save(monkeypatch):
    rows = [dict(WANT[0]), {**WANT[1], "description": "Construction material"}]
    (form, ok, detail), uploads = _run(monkeypatch, rows)
    assert not ok and "Description 被替换" in detail
    assert len(uploads) == 2                       # 照旧重建（第 3 轮核对后不再重建）
    assert len(e._DESC_ONLY_ROWS) == 2             # 调用方据此照样保存、标需核对


def test_row_count_mismatch_is_not_kept(monkeypatch):
    (form, ok, detail), _ = _run(monkeypatch, [dict(WANT[0])])
    assert not ok
    assert e._DESC_ONLY_ROWS == []


def test_empty_code_is_not_kept(monkeypatch):
    rows = [dict(WANT[0]), {**WANT[1], "code": "", "description": "Construction material"}]
    (form, ok, detail), _ = _run(monkeypatch, rows)
    assert not ok
    assert e._DESC_ONLY_ROWS == []

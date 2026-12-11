"""R-115（用户 2026-12-07）：录票阶段只保证明细和票面一致，保存前勾稽比「要录的明细合计」，不比票面税前。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import erp_entry as e  # noqa: E402

ENTRY = {"amount_before_tax": "100.00", "lines": [{"quantity": "2", "unit_price": "40"}]}


def test_matches_entry_lines_not_face_total():
    status, text = e.check_line_amounts([{"quantity": "2", "unit_price": "40"}], ENTRY)
    assert status == "ok" and "录入明细合计 80.00" in text


def test_form_differs_from_entry_lines():
    status, _ = e.check_line_amounts([{"quantity": "2", "unit_price": "50"}], ENTRY)
    assert status == "mismatch"


def test_falls_back_to_face_when_lines_incomplete():
    entry = {"amount_before_tax": "100.00", "lines": [{"quantity": None, "unit_price": "40"}]}
    assert e.check_line_amounts([{"quantity": "1", "unit_price": "100"}], entry)[0] == "ok"

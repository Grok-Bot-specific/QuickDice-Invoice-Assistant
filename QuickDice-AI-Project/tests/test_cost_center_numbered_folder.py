"""2026-12-07 实测：没录的票被归到「Alpha Project(1)」目录后补录，成本中心匹配不上、录成空（2341 / PUR-2026-020548）。"""
from types import SimpleNamespace

from quickdice.erp.entrydata import _pick_cost_center

CENTERS = [SimpleNamespace(code="Z-0016", name="Alpha Project"),
           SimpleNamespace(code="Z-0015", name="Delta-1 IPP CCGT Project")]


def test_numbered_folder_still_matches():
    assert _pick_cost_center(r"C:\票\1124-1130发票\Alpha Project(1)\2341.pdf", CENTERS) == "Z-0016"
    assert _pick_cost_center(r"C:\票\Delta-1 IPP CCGT Project （2）\x.pdf", CENTERS) == "Z-0015"


def test_plain_folder_unchanged():
    assert _pick_cost_center(r"C:\票\Alpha Project\x.pdf", CENTERS) == "Z-0016"
    assert _pick_cost_center(r"C:\票\Unknown Project(1)\x.pdf", CENTERS) == ""

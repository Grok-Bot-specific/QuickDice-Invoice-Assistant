import pytest

from quickdice.erp import win_gui as g

MAX = (-10, -10, 1930, 1030)


def test_anchor_reproduces_documented_coordinates_when_maximized():
    assert g.target(MAX, "attach") == (1163, 986)
    assert g.target(MAX, "save") == (116, 986)
    assert g.target(MAX, "print") == (356, 986)


def test_dangerous_buttons_are_refused():
    for name in ("post_to_ledgers", "verify", "approve"):
        with pytest.raises(g.GeometryError):
            g.target(MAX, name)


def test_small_window_geometry_is_rejected():
    with pytest.raises(g.GeometryError):
        g.target((-10, -10, 1360, 760), "attach")

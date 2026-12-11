import pytest

from quickdice.erp.adapter import ErpNotVerified, PywinautoErpAdapter
from quickdice.erp.selectors import ErpSelectors


def test_erp_selectors_are_unverified_by_default():
    assert ErpSelectors().verified is False


def test_adapter_refuses_actions_before_ui_map_verification():
    adapter = PywinautoErpAdapter()
    with pytest.raises(ErpNotVerified):
        adapter.connect("TEST COMPANY")

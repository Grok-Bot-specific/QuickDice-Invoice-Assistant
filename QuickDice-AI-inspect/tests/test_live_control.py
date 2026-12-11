"""2026-12-06 用户要求：暂停立刻停键鼠、终止及时、勾选点一下立刻生效。"""
import threading

import pytest

from quickdice_inspect.models import InvoiceExpected
from quickdice_inspect.ui.window import InspectWorker, _InputGateMixin


class _Stop(BaseException):
    pass


class _Keys:
    StopRequested = _Stop

    def __init__(self):
        self.gate = None

    def set_gate(self, fn):
        self.gate = fn


class _Erp:
    def __init__(self):
        self.keys = _Keys()


class _G(_InputGateMixin):
    def __init__(self):
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()


def _exp(v):
    return InvoiceExpected(pdf_path=f"{v}.pdf", filename=f"{v}.pdf", voucher_no=v)


def test_gate_installs_and_stops_once():
    g, erp = _G(), _Erp()
    g._install_gate(erp)
    assert erp.keys.gate == g._input_gate
    erp.keys.gate()                               # 没暂停没终止：直接放行
    g._stop_event.set()
    with pytest.raises(_Stop):
        erp.keys.gate()
    erp.keys.gate()                               # 只拦一次：之后放行，让核对器 Back 退出
    g._remove_gate()
    assert erp.keys.gate is None


def test_worker_live_selection():
    w = InspectWorker.__new__(InspectWorker)
    w.rows = [(0, _exp("A")), (1, _exp("B"))]
    w._sel_lock = threading.Lock()
    w._selected = {0, 1}
    w._latest = dict(w.rows)
    added, removed = w.update_selection([(0, _exp("A")), (2, _exp("C"))])
    assert added == [2] and removed == [1]
    assert [r for r, _ in w.rows] == [0, 1, 2]    # 新勾选排到最后
    assert w._selected == {0, 2}                  # 取消的那张还没轮到就跳过

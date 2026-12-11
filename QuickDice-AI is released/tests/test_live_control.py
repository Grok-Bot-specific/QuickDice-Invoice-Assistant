"""2026-12-06 用户要求：暂停立刻停键鼠、终止及时（过账中绝不打断）、勾选点一下立刻生效。"""
import threading
from types import SimpleNamespace

import pytest

from quickdice_release.models import InvoiceExpected
from quickdice_release.ui.window import ReleaseWorker


class _Stop(BaseException):
    pass


def _worker():
    w = ReleaseWorker.__new__(ReleaseWorker)
    w._stop_event = threading.Event()
    w._pause_event = threading.Event()
    w._pause_event.set()                          # 发布应用：置位 = 运行中
    w._stop_acked = False
    w._stop_cls = _Stop
    w._releaser = SimpleNamespace(_post_clicked=False)
    return w


def _exp(v):
    return InvoiceExpected(pdf_path=f"{v}.pdf", filename=f"{v}.pdf", voucher_no=v)


def test_stop_raises_once_before_post():
    w = _worker()
    w._input_gate()
    w._stop_event.set()
    with pytest.raises(_Stop):
        w._input_gate()
    w._input_gate()                               # 之后放行：让发布器 Back 退出


def test_stop_never_interrupts_posting():
    w = _worker()
    w._releaser._post_clicked = True              # 已点 Post to Ledgers：过账不可撤回
    w._stop_event.set()
    w._input_gate()                               # 不抛


def test_live_selection():
    w = _worker()
    w.items = [(0, _exp("A")), (1, _exp("B"))]
    w._sel_lock = threading.Lock()
    w._selected = {0, 1}
    w._latest = dict(w.items)
    added, removed = w.update_selection([(1, _exp("B")), (5, _exp("F"))])
    assert added == [5] and removed == [0]
    assert [r for r, _ in w.items] == [0, 1, 5]

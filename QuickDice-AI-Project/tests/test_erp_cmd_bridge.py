"""本地指令轮询（data/erp-cmd.json）单元测试。"""
from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from quickdice.ui import erp_entry_page as mod


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    return app


def _make_page(monkeypatch, tmp_path: Path):
    cmd_file = tmp_path / "erp-cmd.json"
    status_file = tmp_path / "erp-cmd-status.json"
    monkeypatch.setattr(mod, "CMD_FILE", cmd_file)
    monkeypatch.setattr(mod, "CMD_STATUS_FILE", status_file)
    monkeypatch.setattr(mod.entrydata, "load", lambda: {
        "INV-001": {
            "invoice_no": "INV-001",
            "supplier_name": "Acme",
            "supplier_status": "existing",
            "recognized": True,
            "invoice_date": "2026-11-01",
            "invoice_total": "100.00",
            "lines": [{"code": "A"}],
            "issues": [],
            "issue_details": [],
        },
        "INV-002": {
            "invoice_no": "INV-002",
            "supplier_name": "Beta",
            "supplier_status": "new",
            "recognized": True,
            "invoice_date": "2026-11-02",
            "invoice_total": "200.00",
            "lines": [{"code": "B"}],
            "issues": ["供应商VAT格式不对"],
            "issue_details": [{"level": "error", "code": "vat_format", "text": "供应商VAT格式不对"}],
        },
    })
    monkeypatch.setattr(
        "quickdice.ui.erp_account_guard.check",
        lambda name, title=None: SimpleNamespace(ok=True, erp_name="DEMO", config_name=name, detail="与配置一致"),
    )
    called: list[tuple] = []
    win = SimpleNamespace(
        company_box=SimpleNamespace(currentText=lambda: "DEMO"),
        _start_fast_invoices=lambda: called.append(("fast_invoices",)),
        _current_config=lambda: SimpleNamespace(invoice_root=""),
    )
    page = mod.ErpEntryPage(win)
    page._account_timer.stop()
    page._cmd_timer.stop()
    return page, cmd_file, status_file, called


def test_poll_cmd_status_and_dedupe(qapp, monkeypatch, tmp_path):
    page, cmd_file, status_file, _ = _make_page(monkeypatch, tmp_path)
    cmd_file.write_text(json.dumps({"id": "c1", "action": "status"}), encoding="utf-8")
    page._poll_cmd()
    assert not cmd_file.exists()
    st = json.loads(status_file.read_text(encoding="utf-8"))
    assert st["id"] == "c1"
    assert st["ok"] is True
    assert st["total_rows"] == 2
    assert st["selected_keys"] == ["INV-001"]

    # 同 id 不重复执行
    status_file.unlink()
    cmd_file.write_text(json.dumps({"id": "c1", "action": "status"}), encoding="utf-8")
    page._poll_cmd()
    assert not status_file.exists()


def test_poll_cmd_reidentify_and_select_and_start(qapp, monkeypatch, tmp_path):
    page, cmd_file, status_file, called = _make_page(monkeypatch, tmp_path)
    monkeypatch.setattr(page, "start", lambda: called.append(("start", page.selected())))

    # 精准选票并开始录票
    cmd_file.write_text(json.dumps({"id": "c2", "action": "start", "keys": ["INV-001"]}), encoding="utf-8")
    page._poll_cmd()
    st = json.loads(status_file.read_text(encoding="utf-8"))
    assert st["ok"] is True
    assert ("start", ["INV-001"]) in called

    # 触发 AI 识别
    cmd_file.write_text(json.dumps({"id": "c3", "action": "reidentify", "engine": "ai"}), encoding="utf-8")
    page._poll_cmd()
    st = json.loads(status_file.read_text(encoding="utf-8"))
    assert st["ok"] is True
    assert ("fast_invoices",) in called
    page.stop_run_clock()


def test_poll_cmd_blocks_start_when_account_not_connected(qapp, monkeypatch, tmp_path):
    page, cmd_file, status_file, called = _make_page(monkeypatch, tmp_path)
    monkeypatch.setattr(
        "quickdice.ui.erp_account_guard.check",
        lambda name, title=None: SimpleNamespace(ok=False, erp_name="", config_name=name, detail="ERP 未运行或未登录"),
    )
    page._refresh_account()
    assert not page.run_btn.isEnabled()
    monkeypatch.setattr(page, "start", lambda: called.append(("start",)))

    cmd_file.write_text(json.dumps({"id": "c4", "action": "start"}), encoding="utf-8")
    page._poll_cmd()
    st = json.loads(status_file.read_text(encoding="utf-8"))
    assert st["ok"] is False
    assert "不可用" in st["detail"]
    assert not called

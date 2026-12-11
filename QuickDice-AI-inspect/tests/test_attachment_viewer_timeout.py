"""2026-12-07 实测：慢网下 12s 内 Document Viewer 没出来被当成「无附件」，对已有附件的 020391/020424 去补传。"""
from quickdice_inspect import erp_inspector
from quickdice_inspect.erp_inspector import ErpInspector


class _FakeErp:
    def activate(self, *a, **k):
        pass

    def click(self, *a, **k):
        pass

    def find(self, title):
        return None  # Document Viewer 一直没出来


def test_viewer_never_opens_means_unknown_not_missing(monkeypatch):
    clock = iter(range(0, 10_000))
    monkeypatch.setattr(erp_inspector.time, "time", lambda: next(clock))
    monkeypatch.setattr(erp_inspector.time, "sleep", lambda s: None)
    monkeypatch.setattr(erp_inspector, "_dismiss_file_picker_dialog", lambda *a, **k: False)
    monkeypatch.setattr(erp_inspector, "dismiss_erp_popups", lambda *a, **k: None)
    logs = []
    insp = object.__new__(ErpInspector)
    insp._erp = _FakeErp()
    insp.log = logs.append
    present, inv = insp._read_attachment_invoice_no(None, "62452")
    assert present is None and inv == ""
    assert any("附件状态未知" in m for m in logs)


def test_file_picker_still_means_missing(monkeypatch):
    monkeypatch.setattr(erp_inspector.time, "sleep", lambda s: None)
    monkeypatch.setattr(erp_inspector, "_dismiss_file_picker_dialog", lambda *a, **k: True)
    insp = object.__new__(ErpInspector)
    insp._erp = _FakeErp()
    insp.log = lambda m: None
    present, _ = insp._read_attachment_invoice_no(None, "62452")
    assert present is False

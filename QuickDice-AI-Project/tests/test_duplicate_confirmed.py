"""R-127：人工确认「同号不同票」后查重放行，但只放行登记过的那几张已录凭证。"""
import json

from quickdice.erp import ledger


def test_confirmed_distinct_lets_reused_number_through(tmp_path, monkeypatch):
    led = tmp_path / "invoice-ledger.json"
    led.write_text(json.dumps({"entries": [
        {"invoice_no": "SI-004", "voucher_no": "PUR-2026-017550"},
        {"invoice_no": "SI-004", "voucher_no": "PUR-2026-018113"},
    ]}), encoding="utf-8")
    conf = tmp_path / "duplicate-confirmed.json"
    monkeypatch.setattr(ledger, "DATA_DIR", tmp_path)
    assert ledger.check("SI-004", path=led)["level"] == "suspect"          # 没确认：照旧拦

    conf.write_text(json.dumps({"SI-004": {"distinct_from": ["PUR-2026-017550"]}}), encoding="utf-8")
    r = ledger.check("SI-004", path=led)
    assert r["level"] == "suspect" and [h["voucher_no"] for h in r["hits"]] == ["PUR-2026-018113"]  # 只排除登记的

    conf.write_text(json.dumps({"SI 004": {"distinct_from": ["pur-2026-017550", "PUR-2026-018113"]}}), encoding="utf-8")
    r = ledger.check("SI-004", path=led)
    assert r["level"] == "none" and "人工确认" in r["reason"]

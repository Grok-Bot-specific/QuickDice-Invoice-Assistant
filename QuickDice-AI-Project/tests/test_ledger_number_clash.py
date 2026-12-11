"""N5（用户 2026-12-07：查重「要看票面、发票号」）：同号票，旧票票面卖方 VAT 和新票差很多位 = 撞号，不算重复。
实测 1124-1130：5、151、164、204、2342 都是别家供应商的同号票；2341 读错 1 位仍要拦。"""
import json

from quickdice.erp import ledger


def _book(tmp_path, entries, roots=()):
    p = tmp_path / "ledger.json"
    p.write_text(json.dumps({"version": 1, "scanned_roots": list(roots), "entries": entries}), encoding="utf-8")
    return p


def test_old_face_vat_far_apart_is_clash(tmp_path, monkeypatch):
    p = _book(tmp_path, [{"invoice_no": "204", "voucher_no": "PUR-1", "source_pdf": "x.pdf"}])
    monkeypatch.setattr(ledger, "_face_vat", lambda pdf, roots=None: "300624348700003")
    r = ledger.check("204", "370088465600003", path=p)
    assert r["level"] == "none" and "撞号" in r["reason"]


def test_one_digit_misread_still_suspect(tmp_path, monkeypatch):
    p = _book(tmp_path, [{"invoice_no": "2341", "voucher_no": "PUR-2", "supplier_vat": "370699889300003"}])
    r = ledger.check("2341", "370696889300003", path=p)
    assert r["level"] == "suspect"


def test_unreadable_old_face_stays_suspect(tmp_path, monkeypatch):
    p = _book(tmp_path, [{"invoice_no": "5", "voucher_no": "PUR-3", "source_pdf": "gone.pdf"}])
    monkeypatch.setattr(ledger, "_face_vat", lambda pdf, roots=None: "")
    assert ledger.check("5", "377976217700003", path=p)["level"] == "suspect"


def test_one_of_two_hits_same_supplier_keeps_suspect(tmp_path, monkeypatch):
    p = _book(tmp_path, [{"invoice_no": "5", "voucher_no": "A", "source_pdf": "a.pdf"},
                         {"invoice_no": "5", "voucher_no": "B", "source_pdf": "b.pdf"}])
    monkeypatch.setattr(ledger, "_face_vat",
                        lambda pdf, roots=None: "373509007300003" if pdf == "a.pdf" else "")
    r = ledger.check("5", "377976217700003", path=p)
    assert r["level"] == "suspect" and [h["voucher_no"] for h in r["hits"]] == ["B"]


def test_moved_folder_found_by_name(tmp_path):
    root = tmp_path / "第三季度采购"
    (root / "10月份 - 录入完成").mkdir(parents=True)
    moved = root / "10月份 - 录入完成" / "PUR-9=1013=2342.pdf"
    moved.write_bytes(b"%PDF")
    assert ledger._locate(str(root / "10月份" / moved.name), [str(root)]) == str(moved)
    assert ledger._locate(str(root / "10月份" / "none.pdf"), [str(root)]) == ""

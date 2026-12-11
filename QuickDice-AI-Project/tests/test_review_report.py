"""录票结束后的「需人工核实的发票」表格（用户 2026-11-23）。"""
from quickdice.ui.review_report import as_tsv, collect_review_rows


def test_collect_review_rows_covers_all_kinds(tmp_path):
    long_pdf = tmp_path / "02-281231 2026-09-20.pdf"
    long_pdf.write_bytes(b"%PDF")
    results = [
        {"invoice": "A", "ok": True, "voucher_no": "PUR-1", "warnings": ["金额勾稽不一致"], "error": ""},
        {"invoice": "B", "ok": False, "voucher_no": "PUR-2", "error": "RuntimeError: PDF 文件对话框未出现"},
        {"invoice": "C", "ok": False, "skipped": True, "error": "NEEDS_REVIEW: x", "warnings": ["x"]},
        {"invoice": "D", "ok": False, "skipped": True, "error": "DUPLICATE: 已录 PUR-0", "warnings": ["已录 PUR-0"]},
        {"invoice": "E", "ok": True, "voucher_no": "PUR-3", "warnings": [], "error": ""},
    ]
    rows = {
        "C": {"source_pdf": "C 2026.pdf", "issue_details": [{"level": "error", "text": "文件名票号写错"}]},
        "E": {"issue_details": [{"level": "info", "text": "金额已反算"}]},
        "F": {"source_pdf": "F.pdf", "issue_details": [{"level": "error", "text": "复验不一致"}]},
        "G": {"issue_details": []},
    }
    long_list = [{"path": str(long_pdf), "pages": 31}, {"path": r"D:\other\x.pdf", "pages": 25}]
    out = collect_review_rows(results, rows, long_list, str(tmp_path))
    by = {r["invoice"]: r for r in out}
    assert set(by) == {"A", "B", "C", "D", "F", "02-281231"}          # E 没问题、G 没问题、别处的长票都不列
    assert out[0]["invoice"] == "B" and "PUR-2" in by["B"]["detail"]    # 失败排最前，并提示可能占了凭证号
    assert "文件名" in by["C"]["advice"]
    assert by["F"]["status"].startswith("未录")
    assert "31 页" in by["02-281231"]["detail"]
    assert as_tsv(out).count("\n") == len(out)

"""2026-11-22 问题清单修复的离线回归：A5 / A9 / A7 / B1 / B2 / B3。"""
from quickdice.erp import entrydata
from quickdice.erp.entrydata import (amount_identity_issue, invoice_filename_issue, normalize_vat,
                                     vat_format_issue)


def test_normalize_vat_arabic_digits_and_spaces():
    assert normalize_vat("٣٧٠٧٥٢٣٩٦٨١٤٠٠٣") == "370752396814003"
    assert normalize_vat(" 370 752-396814003 ") == "370752396814003"
    assert normalize_vat(370752396814003) == "370752396814003"
    assert normalize_vat("CR-1234") == "CR-1234"       # 含字母：原样保留，不硬转
    assert normalize_vat(None) == ""


def test_vat_format_issue():
    assert vat_format_issue("370752396814003") == ""
    assert vat_format_issue("") == ""
    assert "格式不对" in vat_format_issue("31012345678900")      # 14 位
    assert "格式不对" in vat_format_issue("210123456789003")     # 首位不是 3


def test_amount_identity_issue():
    assert amount_identity_issue("100.00", "15.00", "115.00") == ""
    assert amount_identity_issue("100.00", "15.00", "115.03") == ""          # 分位误差容忍
    assert "不闭合" in amount_identity_issue("100.00", "15.00", "125.00")
    assert amount_identity_issue(None, "15.00", "115.00") == ""              # 缺值不判
    assert amount_identity_issue("1,000.00", "150", "1150") == ""


def test_invoice_filename_issue_catches_missing_letter():
    # 实测样本：识别漏读一个 J
    assert "不一致" in invoice_filename_issue("ALPHA-DMO-005-015", r"C:\x\ALPHA-DEMO-005-015 2026-10-24.pdf")
    assert "不一致" in invoice_filename_issue("ALPHA-DMO-005-015", r"C:\x\PUR-2026-019886=1026=ALPHA-DEMO-005-015.pdf")
    assert invoice_filename_issue("ALPHA-DEMO-005-014", r"C:\x\ALPHA-DEMO-005-014 2026-10-24.pdf") == ""
    # 文件名里根本没有票号：不报
    assert invoice_filename_issue("8850169481", r"C:\x\scan 2026-10-18.pdf") == ""
    assert invoice_filename_issue("8850169481", r"C:\x\8850169481 2026-10-18.pdf") == ""


def _extraction(tmp_path, number, vat, net, tax, total, pdf_name):
    import json
    root = tmp_path / "ext" / "company-1" / "phase2ba3-ai" / "b1"
    root.mkdir(parents=True)
    pdf = tmp_path / pdf_name
    pdf.write_bytes(b"%PDF-1.4\n")
    doc = {
        "identity": "id1",
        "original_model_output": {
            "invoice_info": {"supplier_invoice_no": number, "invoice_date": "2026-10-24"},
            "supplier_info": {"supplier_name": "Test Supplier", "supplier_vat_number": vat},
            "totals": {"amount_before_tax": net, "vat_amount": tax, "invoice_total": total},
            "items": [{"english_description": "Item", "quantity": 1, "unit_price": net, "unit": "PCS"}],
        },
    }
    (root / "x.extraction.json").write_text(json.dumps(doc), encoding="utf-8")
    (root / "batch.json").write_text(json.dumps({"files": {"id1": {"source": str(pdf)}}}), encoding="utf-8")
    return tmp_path / "ext"


def test_build_adds_leveled_issues(tmp_path):
    ext = _extraction(tmp_path, "ALPHA-DMO-005-015", "٣٧٠٧٥٢٣٩٦٨١٤٠٠٣", "100.00", "15.00", "120.00",
                      "ALPHA-DEMO-005-015 2026-10-24.pdf")
    rows = entrydata.build(preflight_dir=tmp_path / "none", out_path=tmp_path / "out.json",
                           infer_units=False, infer_arabic=False, extraction_root=ext, check_qr=False)
    row = rows["ALPHA-DEMO-005-015"]                                 # R-122：DMO 看错字 → 用文件名票号
    assert row["supplier_vat"] == "370752396814003"                    # B2 阿拉伯数字已规整
    assert row["vat_amount"] == "15.00"
    codes = {d["code"]: d["level"] for d in row["issue_details"]}
    assert codes["amount_identity"] == "warn"                          # B1；R-115 票面合计留给检查 / 发布，不拦录入
    assert codes["invoice_vs_filename"] == "warn"                      # A5 → R-122 按文件名录、提示核对
    assert "vat_format" not in codes
    assert row["issues"] == [d["text"] for d in row["issue_details"]]  # 旧字段保持字符串列表


def _extraction_sha(tmp_path, name, number, pdf_path, sha):
    import json
    root = tmp_path / "ext" / "company-1" / "phase2ba3-ai" / name
    root.mkdir(parents=True)
    doc = {
        "identity": name, "candidate": {"sha256": sha},
        "original_model_output": {
            "invoice_info": {"supplier_invoice_no": number, "invoice_date": "2026-10-24"},
            "supplier_info": {"supplier_name": "S", "supplier_vat_number": "370752396814003"},
            "totals": {"amount_before_tax": "100", "vat_amount": "15", "invoice_total": "115"},
            "items": [{"english_description": "Item", "quantity": 1, "unit_price": "100", "unit": "PCS"}],
        },
    }
    (root / "x.extraction.json").write_text(json.dumps(doc), encoding="utf-8")
    (root / "batch.json").write_text(json.dumps({"files": {name: {"source": str(pdf_path)}}}), encoding="utf-8")


def test_build_only_current_path_and_skips_renamed(tmp_path):
    """用户规则：只录当前路径里的票；录完改名为 PUR-…=日期=票号.pdf 的不再列出（按内容哈希认）。"""
    import hashlib
    inv = tmp_path / "current"
    inv.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    pending = inv / "A-001 2026-10-24.pdf"
    pending.write_bytes(b"%PDF pending")
    original = inv / "B-002 2026-10-24.pdf"                       # 识别时的名字，录完后改名
    renamed = inv / "PUR-2026-019999=1024=B-002.pdf"
    renamed.write_bytes(b"%PDF entered")
    outside = other / "C-003 2026-10-24.pdf"
    outside.write_bytes(b"%PDF outside")
    sha = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
    _extraction_sha(tmp_path, "a", "A-001", pending, sha(pending))
    _extraction_sha(tmp_path, "b", "B-002", original, sha(renamed))
    _extraction_sha(tmp_path, "c", "C-003", outside, sha(outside))
    rows = entrydata.build(preflight_dir=tmp_path / "none", out_path=tmp_path / "out.json",
                           infer_units=False, infer_arabic=False, extraction_root=tmp_path / "ext",
                           check_qr=False, invoice_root=inv, company_vat="300000000000003")
    assert list(rows) == ["A-001"]
    assert rows["A-001"]["source_pdf"] == str(pending)
    stats = entrydata.LAST_BUILD_STATS
    assert stats["skipped_entered"] == ["B-002"] and stats["skipped_outside"] == 1
    # 不给路径时行为不变（兼容老调用）
    rows_all = entrydata.build(preflight_dir=tmp_path / "none", out_path=tmp_path / "out2.json",
                               infer_units=False, infer_arabic=False, extraction_root=tmp_path / "ext",
                               check_qr=False)
    assert set(rows_all) == {"A-001", "B-002", "C-003"}


def test_build_prefers_newest_extraction_per_pdf(tmp_path):
    """再次识别后同一 PDF 有新旧两份结果：取新的，旧票号不再冒出来。"""
    import os
    import time
    pdf = tmp_path / "X 2026-10-24.pdf"
    pdf.write_bytes(b"%PDF x")
    _extraction_sha(tmp_path, "old", "OLD-NO-1", pdf, "same-sha")
    old_file = next((tmp_path / "ext").rglob("old/x.extraction.json"))
    past = time.time() - 3600
    os.utime(old_file, (past, past))
    _extraction_sha(tmp_path, "new", "NEW-NO-1", pdf, "same-sha")
    rows = entrydata.build(preflight_dir=tmp_path / "none", out_path=tmp_path / "out.json",
                           infer_units=False, infer_arabic=False, extraction_root=tmp_path / "ext", check_qr=False)
    assert list(rows) == ["NEW-NO-1"]


def test_build_ignores_verify_pass_extraction(tmp_path):
    """复验那份结果更新也不采用：只用正式识别。"""
    import json
    import os
    import time
    pdf = tmp_path / "V 2026-10-24.pdf"
    pdf.write_bytes(b"%PDF v")
    _extraction_sha(tmp_path, "primary", "V-1", pdf, "sha-v")
    _extraction_sha(tmp_path, "verify", "V-1-VERIFY", pdf, "sha-v")
    base = tmp_path / "ext" / "company-1" / "phase2ba3-ai"
    for name, fp in (("primary", "seven-fields-a4-v1"), ("verify", "verify-pass-v1")):
        batch = json.loads((base / name / "batch.json").read_text(encoding="utf-8"))
        batch["rule_fingerprint"] = fp
        (base / name / "batch.json").write_text(json.dumps(batch), encoding="utf-8")
    past = time.time() - 3600
    os.utime(base / "primary" / "x.extraction.json", (past, past))
    entrydata._FINGERPRINTS.clear()
    rows = entrydata.build(preflight_dir=tmp_path / "none", out_path=tmp_path / "out.json",
                           infer_units=False, infer_arabic=False, extraction_root=tmp_path / "ext", check_qr=False)
    assert list(rows) == ["V-1"]


def test_comma_decimal_amounts_resolved_by_line_sum():
    """N25 实测样本 9210075892：87,900 + 13,185 = 101,085，明细 26×2.95 + 4×2.8 = 87.90 → 逗号是小数点。"""
    payload = {"amount_before_tax": "87,900", "vat_amount": "13,185", "invoice_total": "101,085"}
    lines = [{"quantity": 26, "unit_price": 2.95}, {"quantity": 4, "unit_price": 2.8}]
    note = entrydata.normalize_comma_amounts(payload, lines)
    assert payload == {"amount_before_tax": "87.900", "vat_amount": "13.185", "invoice_total": "101.085"}
    assert "小数点" in note
    # 真正的千分位（明细合计 87900）不改成小数
    big = {"amount_before_tax": "87,900", "vat_amount": "13,185", "invoice_total": "101,085"}
    assert entrydata.normalize_comma_amounts(big, [{"quantity": 1, "unit_price": 87900}]) == ""
    assert big["amount_before_tax"] == "87900"


def test_build_reads_verify_review(tmp_path):
    """N23：复验不一致 / 票面硬伤要传到录入数据，标为必须核对。"""
    import json
    pdf = tmp_path / "R 2026-10-24.pdf"
    pdf.write_bytes(b"%PDF r")
    _extraction_sha(tmp_path, "r", "R-1", pdf, "sha-r")
    ext = next((tmp_path / "ext").rglob("r/x.extraction.json"))
    ext.with_name("x.review.json").write_text(json.dumps(
        {"agree": False, "diff": ["invoice_total 115 vs 151"], "ticket_issue": ""}), encoding="utf-8")
    rows = entrydata.build(preflight_dir=tmp_path / "none", out_path=tmp_path / "out.json",
                           infer_units=False, infer_arabic=False, extraction_root=tmp_path / "ext", check_qr=False)
    codes = {d["code"]: d["level"] for d in rows["R-1"]["issue_details"]}
    assert codes.get("verify_disagree") == "error"


def test_selfcheck_drives_argument(monkeypatch):
    from quickdice.erp import selfcheck
    seen = {}
    monkeypatch.setattr(selfcheck, "run", lambda drives, writable: (seen.setdefault("d", drives), ([], True))[1])
    selfcheck.main(["--drives=C, E"])
    assert seen["d"] == ("C", "E")


def test_progress_adapter_accepts_two_and_three_args():
    from quickdice.fast_batch import _progress_adapter
    got = []
    _progress_adapter(lambda a, b: got.append((a, b)))(1, 2, "detail")
    _progress_adapter(lambda a, b, c: got.append((a, b, c)))(1, 2, "detail")
    _progress_adapter(lambda *args: got.append(args))(1, 2)
    assert got == [(1, 2), (1, 2, "detail"), (1, 2)]


def test_pages_module_has_page_symbol():
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from quickdice.ui import pages
    assert pages.Page.MODEL is not None


# ---- R-57（2026-11-23）：票号必须与票面一致；与文件名不一致要重读票面判断谁错 ----

def test_filename_check_catches_dropped_trailing_letter():
    # 实测：票面 2079363RI，识别 2079363R；旧写法「包含即一致」放过了
    assert "不一致" in invoice_filename_issue("2079363R", r"C:\x\2079363RI 2026-10-26.pdf")
    assert "不一致" in invoice_filename_issue("2079363RI", r"C:\x\2079363R 2026-10-26.pdf")
    assert invoice_filename_issue("2079363RI", r"C:\x\PUR-2026-019896=1026=2079363RI.pdf") == ""
    assert invoice_filename_issue("2026/33077", r"C:\x\2026-33077 2026-10-20.pdf") == ""


def test_invoice_no_verdict():
    from quickdice.fast_batch import _invoice_no_verdict
    assert _invoice_no_verdict("2079363R", "2079363RI", "2079363RI") == "filename_ok"
    assert _invoice_no_verdict("2079363R", "2079363RI", "2079363R") == "filename_wrong"
    assert _invoice_no_verdict("2079363R", "2079363RI", "") == "unclear"
    assert _invoice_no_verdict("2079363R", "2079363RI", "2079368RI") == "unclear"


def _with_review(tmp_path, number, pdf_name, check):
    import json
    ext = _extraction(tmp_path, number, "370752396814003", "100.00", "15.00", "115.00", pdf_name)
    review = ext / "company-1" / "phase2ba3-ai" / "b1" / "x.review.json"
    review.write_text(json.dumps({"agree": True, "invoice_no_check": check}), encoding="utf-8")
    return entrydata.build(preflight_dir=tmp_path / "none", out_path=tmp_path / "out.json",
                           infer_units=False, infer_arabic=False, extraction_root=ext, check_qr=False)


def test_build_corrects_number_when_face_matches_filename(tmp_path):
    rows = _with_review(tmp_path, "2079363R", "2079363RI 2026-10-26.pdf",
                        {"recognized": "2079363R", "filename": "2079363RI", "face": "2079363RI",
                         "verdict": "filename_ok"})
    assert list(rows) == ["2079363RI"]
    codes = {d["code"]: d["level"] for d in rows["2079363RI"]["issue_details"]}
    assert codes["invoice_vs_filename"] == "info"


def test_build_renames_file_when_filename_wrong(tmp_path):
    # R-116（用户 2026-12-07）：两次读票面一致、文件名写错 → 以票面为准，直接改文件名，不再拦
    rows = _with_review(tmp_path, "2079363RI", "2079363R 2026-10-26.pdf",
                        {"recognized": "2079363RI", "filename": "2079363R", "face": "2079363RI",
                         "verdict": "filename_wrong"})
    row = rows["2079363RI"]
    detail = [d for d in row["issue_details"] if d["code"] == "invoice_vs_filename"]
    assert detail and detail[0]["level"] == "info" and "文件名按票面票号改正" in detail[0]["text"]
    from pathlib import Path
    assert Path(row["source_pdf"]).name == "2079363RI 2026-10-26.pdf" and Path(row["source_pdf"]).is_file()


def test_build_second_time_after_rename_does_not_block(tmp_path):
    # R-119：上次生成已经改成票面票号，识别记录仍是 filename_wrong → 第二次生成不能再拦
    rows = _with_review(tmp_path, "2079363RI", "2079363RI 2026-10-26.pdf",
                        {"recognized": "2079363RI", "filename": "2079363R", "face": "2079363RI",
                         "verdict": "filename_wrong"})
    detail = [d for d in rows["2079363RI"]["issue_details"] if d["code"] == "invoice_vs_filename"]
    assert not detail or detail[0]["level"] != "error"


def test_already_face_named():
    assert entrydata.already_face_named(r"C:\x\2601026351 2026-11-15.pdf", "2601026351")
    assert entrydata.already_face_named(r"C:\x\SI-108848 2026-11-17.pdf", "SI/108848")
    assert not entrydata.already_face_named(r"C:\x\2089 2026-11-15.pdf", "2601026351")
    assert not entrydata.already_face_named(r"C:\x\26010263510 2026-11-15.pdf", "2601026351")


def test_rename_to_face_keeps_date_and_skips_existing(tmp_path):
    src = tmp_path / "S1-108848 2026-11-17.pdf"
    src.write_bytes(b"%PDF")
    assert entrydata.rename_to_face(src, "S1-108848", "SI/108848").endswith("SI-108848 2026-11-17.pdf")
    other = tmp_path / "207 2026-11-26.pdf"
    other.write_bytes(b"%PDF")
    (tmp_path / "354020047 2026-11-26.pdf").write_bytes(b"%PDF")
    assert entrydata.rename_to_face(other, "207", "354020047") == ""      # 目标已存在不覆盖
    done = tmp_path / "PUR-2026-1=1126=207.pdf"
    done.write_bytes(b"%PDF")
    assert entrydata.rename_to_face(done, "207", "354020047") == ""       # 已录命名不动


def test_build_uses_filename_when_unchecked_read_close(tmp_path):
    # R-122（用户 2026-12-07）：没复核、识别和文件名只差一两个字符 → 判定识别读错，用文件名票号（原 R-57 是拦下）
    ext = _extraction(tmp_path, "2079363R", "370752396814003", "100.00", "15.00", "115.00",
                      "2079363RI 2026-10-26.pdf")
    rows = entrydata.build(preflight_dir=tmp_path / "none", out_path=tmp_path / "out.json",
                           infer_units=False, infer_arabic=False, extraction_root=ext, check_qr=False)
    assert "2079363R" not in rows and "2079363RI" in rows
    codes = {d["code"]: d["level"] for d in rows["2079363RI"]["issue_details"]}
    assert codes["invoice_vs_filename"] == "warn"


def test_build_still_blocks_unchecked_far_mismatch(tmp_path):
    # 完全不同的号（不像看错字）不能拿文件名顶
    ext = _extraction(tmp_path, "12050619", "370752396814003", "100.00", "15.00", "115.00",
                      "SIN00013885 2026-10-11.pdf")
    rows = entrydata.build(preflight_dir=tmp_path / "none", out_path=tmp_path / "out.json",
                           infer_units=False, infer_arabic=False, extraction_root=ext, check_qr=False)
    codes = {d["code"]: d["level"] for d in rows["12050619"]["issue_details"]}
    assert codes["invoice_vs_filename"] == "error"


def test_filename_fallback_no_rules():
    f = entrydata.filename_fallback_no
    nabah = r"C:\x\Kappa-DEMO-INV-6.4 2026-11-21.pdf"
    assert f("Kappa-DEMQ-INV-64", nabah, {}) == "Kappa-DEMO-INV-6.4"
    assert f("Kappa-DEMQ-INV-64", nabah, {"verdict": "filename_wrong"}) == ""     # 票面复核说文件名错 → R-116
    assert f("XYZ", r"C:\x\4399 2026-10-07.pdf", {"verdict": "unclear"}) == "4399"  # 两次读票面都不同 → 用文件名
    assert f("4308", r"C:\x\PUR-2026-1=1007=4399.pdf", {}) == ""                   # 已录命名不动
    assert f("4399", r"C:\x\4399 2026-10-07.pdf", {}) == ""                         # 本来一致


# ---- 2026-11-23 实测：文件名按命名规则能解析出票号时严格比对 ----

def test_filename_strict_when_named_by_rule():
    from quickdice.erp.entrydata import filename_invoice_token
    # 完全不同的号原来被当成「文件名没有票号」放过
    assert filename_invoice_token("12050619", r"C:\x\SIN00013885 2026-10-11.pdf") == ("conflict", "SIN00013885")
    assert filename_invoice_token("4308", r"C:\x\4399 2026-10-07.pdf") == ("conflict", "4399")
    assert filename_invoice_token("15-10-2026", r"C:\x\SRINV10026 2026-10-15.pdf")[0] == "conflict"
    # 4 位数票号原来被当成月日片段排除
    assert filename_invoice_token("3667", r"C:\x\3667 2026-10-06.pdf") == ("same", "")
    assert filename_invoice_token("FGC/553", r"C:\x\FGC-553 2026-10-16.pdf") == ("same", "")
    # 文件名没按规则命名、也没有票号：不报
    assert filename_invoice_token("8850169481", r"C:\x\scan 2026-10-18.pdf")[0] == "none"


def test_verify_compare_ignores_format_only_differences():
    from quickdice.fast_batch import _verify_compare
    base = {"invoice_no": "A1", "supplier_vat": "300000000000003", "lines": 2}
    a = dict(base, invoice_date="06-Oct-2026", total="1,114.48")
    assert _verify_compare(a, dict(base, invoice_date="06-Oct-2026 11:20 AM", total="1114.48"))["agree"]
    assert _verify_compare(dict(a, invoice_date="11-10-2026"), dict(a, invoice_date="11 - 10 - 2026"))["agree"]
    assert not _verify_compare(a, dict(a, total="114.49"))["agree"]
    assert not _verify_compare(a, dict(a, invoice_date="07-Oct-2026"))["agree"]


# ---- 2026-11-23 用户要求：预检问题可人工确认 / 更正；金额无论如何认准票面 ----

def _manual_case(tmp_path, number="4308", pdf_name="4399 2026-10-07.pdf", net="100.00", tax="15.00", total="115.00",
                 qty=1, price="100.00"):
    import json
    root = tmp_path / "ext" / "company-1" / "phase2ba3-ai" / "b1"
    root.mkdir(parents=True)
    pdf = tmp_path / pdf_name
    pdf.write_bytes(b"%PDF-1.4\n")
    doc = {"identity": "id1", "candidate": {"sha256": "sha-x"},
           "original_model_output": {
               "invoice_info": {"supplier_invoice_no": number, "invoice_date": "2026-10-07"},
               "supplier_info": {"supplier_name": "Test", "supplier_vat_number": "370752396800003"},
               "totals": {"amount_before_tax": net, "vat_amount": tax, "invoice_total": total},
               "items": [{"english_description": "Item", "quantity": qty, "unit_price": price, "unit": "PCS"}]}}
    (root / "x.extraction.json").write_text(json.dumps(doc), encoding="utf-8")
    (root / "batch.json").write_text(json.dumps({"files": {"id1": {"source": str(pdf)}}}), encoding="utf-8")
    return tmp_path / "ext"


def _build(tmp_path, ext):
    return entrydata.build(preflight_dir=tmp_path / "none", out_path=tmp_path / "out.json",
                           infer_units=False, infer_arabic=False, extraction_root=ext, check_qr=False)


def test_manual_confirm_downgrades_listed_issues(tmp_path):
    from quickdice.erp import manual_review
    ext = _manual_case(tmp_path)
    row = _build(tmp_path, ext)["4308"]
    errors = [d for d in row["issue_details"] if d["level"] == "error"]
    assert errors and row["source_sha"] == "sha-x"
    manual_review.confirm("sha-x", "4308", [d["code"] for d in errors])
    row = _build(tmp_path, ext)["4308"]
    assert not [d for d in row["issue_details"] if d["level"] == "error"]
    assert any(d["text"].startswith("人工已确认") for d in row["issue_details"])


def test_manual_correction_overrides_recognition(tmp_path):
    from quickdice.erp import manual_review
    ext = _manual_case(tmp_path)
    manual_review.correct("sha-x", "4308", {"invoice_no": "4399", "invoice_total": "115.00"})
    rows = _build(tmp_path, ext)
    assert list(rows) == ["4399"]                                     # 人填的票号与文件名一致，不再报冲突
    codes = {d["code"]: d["level"] for d in rows["4399"]["issue_details"]}
    assert codes.get("manual_corrected") == "info" and "invoice_vs_filename" not in codes
    manual_review.correct("sha-x", "4399", {"invoice_no": ""})        # 清空 = 撤销该字段更正
    assert list(_build(tmp_path, ext)) == ["4308"]


def test_large_gap_keeps_lines_as_read(tmp_path):
    # 明细 2×40=80，票面税前 100。R-115（用户 2026-12-07）：录票只保证明细和票面一致，
    # 说不出原因的大差额不再改单价，明细原样录，合计留给检查 / 发布；只提示、不拦
    ext = _manual_case(tmp_path, number="4399", qty=2, price="40.00")
    row = _build(tmp_path, ext)["4399"]
    from decimal import Decimal
    total = sum(Decimal(str(l["quantity"])) * Decimal(str(l["unit_price"])) for l in row["lines"])
    assert total.quantize(Decimal("0.01")) == Decimal("80.00")
    detail = [d for d in row["issue_details"] if d["code"] == "amount_reconciled"][0]
    assert detail["level"] == "warn" and "明细按识别原样录入" in detail["text"]
    assert "lines_vs_net" not in {d["code"] for d in row["issue_details"]}


def test_small_gap_still_rounds_to_face(tmp_path):
    # 几分钱的尾差照旧按票面微调
    ext = _manual_case(tmp_path, number="4399", qty=3, price="33.33")
    row = _build(tmp_path, ext)["4399"]
    from decimal import Decimal
    total = sum(Decimal(str(l["quantity"])) * Decimal(str(l["unit_price"])) for l in row["lines"])
    assert total.quantize(Decimal("0.01")) == Decimal("100.00")


def test_missing_invoice_no_stays_in_list(tmp_path):
    # 12000142 实测：识别票号为空，原来整张票悄悄消失
    ext = _manual_case(tmp_path, number=None, pdf_name="12000142 2026-10-21.pdf")
    rows = _build(tmp_path, ext)
    assert list(rows) == ["12000142"]
    codes = {d["code"]: d["level"] for d in rows["12000142"]["issue_details"]}
    assert codes["invoice_missing"] == "error"
    from quickdice.erp.entrydata import filename_invoice_token
    assert filename_invoice_token("", r"C:\x\12000142 2026-10-21.pdf") == ("conflict", "12000142")


def test_two_files_same_number_are_flagged(tmp_path):
    import json
    ext = _manual_case(tmp_path, number="555", pdf_name="555 2026-10-01.pdf")
    root = tmp_path / "ext" / "company-1" / "phase2ba3-ai" / "b2"
    root.mkdir(parents=True)
    pdf2 = tmp_path / "556 2026-10-01.pdf"
    pdf2.write_bytes(b"%PDF-1.4\n2")
    doc = json.loads((tmp_path / "ext" / "company-1" / "phase2ba3-ai" / "b1" / "x.extraction.json").read_text(encoding="utf-8"))
    doc["identity"] = "id2"
    doc["candidate"]["sha256"] = "sha-y"
    (root / "y.extraction.json").write_text(json.dumps(doc), encoding="utf-8")
    (root / "batch.json").write_text(json.dumps({"files": {"id2": {"source": str(pdf2)}}}), encoding="utf-8")
    row = _build(tmp_path, ext)["555"]
    detail = [d for d in row["issue_details"] if d["code"] == "same_number"]
    assert detail and detail[0]["level"] == "error"


def test_deduction_line_dropped_and_spread(tmp_path):
    # Delta-DEMO-INV-09 实测：扣减行被读成 0×0，明细合计比票面税前多 310 却没有任何提示
    import json
    ext = _manual_case(tmp_path, number="R9", pdf_name="R9 2026-10-20.pdf", net="690.00", tax="103.50", total="793.50",
                       qty=10, price="100.00")
    path = next((tmp_path / "ext").rglob("x.extraction.json"))
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["original_model_output"]["items"].append(
        {"english_description": "DEDUCTION FOR PPE VAT 15% (-46.50)", "quantity": 0, "unit_price": 0, "unit": ""})
    path.write_text(json.dumps(doc), encoding="utf-8")
    row = _build(tmp_path, ext)["R9"]
    assert len(row["lines"]) == 1
    from decimal import Decimal
    assert (Decimal(str(row["lines"][0]["quantity"])) * Decimal(str(row["lines"][0]["unit_price"]))).quantize(Decimal("0.01")) == Decimal("690.00")
    codes = {d["code"]: d["level"] for d in row["issue_details"]}
    assert codes["deduction_dropped"] == "info" and "lines_vs_net" not in codes


def test_lines_that_cannot_be_adjusted_are_blocked(tmp_path):
    ext = _manual_case(tmp_path, number="R10", pdf_name="R10 2026-10-20.pdf", qty=None, price="100.00")
    row = _build(tmp_path, ext)["R10"]
    assert {d["code"]: d["level"] for d in row["issue_details"]}.get("lines_vs_net") == "error"


def test_invoice_no_written_differently_from_filename():
    from quickdice.erp.entrydata import filename_invoice_token, invoice_filename_issue
    assert filename_invoice_token("-202605-1 830", r"C:\x\202605-1830 2026-10-24.pdf") == ("format", "202605-1830")
    assert filename_invoice_token("FGC/553", r"C:\x\FGC-553 2026-10-16.pdf") == ("same", "")
    assert filename_invoice_token("2026/00155", r"C:\x\202600155 2026-10-10.pdf") == ("same", "")
    assert filename_invoice_token("12458/2026", r"C:\x\124582026 2026-10-25.pdf") == ("same", "")
    assert "单独重新识别" in invoice_filename_issue("-202605-1 830", r"C:\x\202605-1830 2026-10-24.pdf")


def test_single_lump_line_filled():
    # R-121：整票一行、没数量单价 → 数量 1、单价 = 税前
    lines = [{"description": "INVOICE FOR THE MONTH OF SEPTEMBER 2026", "quantity": None, "unit_price": None}]
    note = entrydata.fill_single_lump_line(lines, "1784.50")
    assert note and lines[0]["quantity"] == "1" and lines[0]["unit_price"] == "1784.50"


def test_single_lump_line_not_touched_otherwise():
    two = [{"quantity": None, "unit_price": None}, {"quantity": None, "unit_price": None}]
    assert entrydata.fill_single_lump_line(two, "100") == ""
    priced = [{"quantity": None, "unit_price": "50"}]
    assert entrydata.fill_single_lump_line(priced, "100") == "" and priced[0]["quantity"] is None
    other = [{"quantity": None, "unit_price": None, "line_amount": "80"}]
    assert entrydata.fill_single_lump_line(other, "100") == ""
    assert entrydata.fill_single_lump_line([{"quantity": None, "unit_price": None}], None) == ""
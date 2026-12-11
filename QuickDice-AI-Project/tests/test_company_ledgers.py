"""2026-11-22 观察中修复：台账按公司名绑定（N4 / 用户要求）、识别台账按已有结果补登记、一次性授权字段。"""
import hashlib
import json

from quickdice import recognition_ledger as rl
from quickdice.domain import CompanyConfig
from quickdice.erp import ledger
from quickdice.paths import company_dir


def test_company_dir_is_stable_and_case_insensitive(tmp_path):
    a = company_dir(tmp_path, "Demo Sample  Trading Co")
    b = company_dir(tmp_path, " demo sample  trading co ")
    c = company_dir(tmp_path, "Another Company")
    assert a == b and a != c and a.parent.name == "companies"


def test_recognition_ledger_separated_by_company_and_legacy_migrated(tmp_path):
    # 旧的全局台账属于第一个使用它的公司
    rl.LEDGER.write_text(json.dumps({"version": 1, "items": {"sha-old": {"status": "generated"}}}), encoding="utf-8")
    assert rl.recognized_shas("Company A") == {"sha-old"}
    assert not rl.LEDGER.exists()                                  # 全局文件已改名，不会再被 B 继承
    assert rl.recognized_shas("Company B") == set()                # 换公司 = 换台账
    rl.mark("sha-b", company="Company B")
    assert rl.recognized_shas("Company B") == {"sha-b"}
    assert rl.recognized_shas("Company A") == {"sha-old"}


def test_entered_ledger_separated_by_company(tmp_path):
    ledger.record_entered("INV-1", "PUR-2026-000001", supplier_vat="370000000000003", company="Company A")
    assert ledger.check("INV-1", "370000000000003", company="Company A")["level"] == "exact"
    assert ledger.check("INV-1", "370000000000003", company="Company B")["level"] == "none"


def test_match_ignores_symbols():
    ledger.merge_history([{"invoice_no": "INV-074", "voucher_no": "PUR-2026-019891", "evidence": "voucher"}],
                         ["x"], company="Company A")
    assert ledger.check("INV/074", company="Company A")["level"] == "suspect"
    assert ledger.check("INV 074", company="Company A")["level"] == "suspect"


def test_local_filename_supersedes_stale_record():
    # 应用早先登记 2079363R → 019886；用户后来把这个空白凭证补成了 ALPHA 那张并改了文件名
    ledger.record_entered("2079363R", "PUR-2026-019886", company="Company A")
    merged = ledger.merge_history(
        [{"invoice_no": "ALPHA-DEMO-005-015", "voucher_no": "PUR-2026-019886", "evidence": "voucher"}],
        ["x"], company="Company A")
    assert merged["superseded"] == 1
    assert ledger.check("2079363R", company="Company A")["level"] == "none"       # 不再误判为已录
    assert ledger.check("ALPHA-DEMO-005-015", company="Company A")["level"] == "suspect"
    data = ledger.load(company="Company A")
    assert data["superseded"][0]["invoice_no"] == "2079363R"                       # 留底，不丢


def test_existing_results_backfill_and_coverage(tmp_path):
    out = tmp_path / "out"
    pdf_dir = tmp_path / "pdfs"
    pdf_dir.mkdir()
    shas = []
    for i in range(3):
        p = pdf_dir / f"inv{i}.pdf"
        p.write_bytes(f"%PDF fake {i}".encode())
        shas.append(hashlib.sha256(p.read_bytes()).hexdigest())
    base = out / ("company-" + hashlib.sha256(b"7").hexdigest()[:16]) / "phase2ba3-ai" / "b"
    base.mkdir(parents=True)
    for i, sha in enumerate(shas[:2]):
        (base / f"{i}.extraction.json").write_text(json.dumps({
            "candidate": {"sha256": sha},
            "original_model_output": {"invoice_info": {"supplier_invoice_no": f"INV-{i}"}}}), encoding="utf-8")
    found = rl.existing_results(out, 7)
    assert found == {shas[0]: "INV-0", shas[1]: "INV-1"}
    assert rl.coverage(pdf_dir, "Company C") == (0, 3)
    assert rl.mark_many(found, company="Company C") == 2
    assert rl.mark_many(found, company="Company C") == 0           # 已登记的不重复
    assert rl.coverage(pdf_dir, "Company C") == (2, 3)             # 还差 1 张 → 按钮应是「AI 识别」，不能整批重跑


def test_coverage_empty_root_is_not_cwd(tmp_path, monkeypatch):
    # N8：空串不能被当成当前目录去遍历
    (tmp_path / "x.pdf").write_bytes(b"%PDF")
    monkeypatch.chdir(tmp_path)
    assert rl.coverage("", "Company D") == (0, 0)
    assert rl.coverage(None, "Company D") == (0, 0)


def test_company_config_has_auto_authorize_flag():
    assert CompanyConfig().auto_authorize_recognition is False

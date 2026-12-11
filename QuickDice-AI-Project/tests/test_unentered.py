"""R-97：整批录完后，把没录的 PDF 挪到「子文件夹(n)」（用户 2026-12-05 要求）。"""
from pathlib import Path

from quickdice import unentered


def _pdf(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"%PDF-1.4")
    return path


def _tree(root: Path):
    done = _pdf(root / "Cost center" / "PUR-2026-020371=1101=156.pdf")
    fail = _pdf(root / "Cost center" / "6100041468 2026-02-08.pdf")
    dup = _pdf(root / "Cost center" / "153 2026-10-29.pdf")
    ok_not_renamed = _pdf(root / "Cost center" / "2026-00241 2026-11-02.pdf")
    deep = _pdf(root / "DURMA" / "sub" / "26107 2026-11-03.pdf")
    top = _pdf(root / "INV-9 2026-11-01.pdf")
    return done, fail, dup, ok_not_renamed, deep, top


def test_moves_unentered_into_suffixed_sibling(tmp_path):
    root = tmp_path / "1101-1105 发票"
    done, fail, dup, ok_nr, deep, top = _tree(root)
    record = {"completed": True, "results": [
        {"invoice": "2026-00241", "ok": True},
        {"invoice": "6100041468", "ok": False, "error": "PAUSED: 明细读不到"},
        {"invoice": "153", "ok": False, "error": "DUPLICATE: 疑似重复：台账显示已录（凭证 PUR-2026-020002）"},
    ]}
    rows = {"2026-00241": {"source_pdf": str(ok_nr)}, "6100041468": {"source_pdf": str(fail)},
            "153": {"source_pdf": str(dup)}}
    plan, reason = unentered.from_batch(root, record, rows)
    assert reason == ""
    got = {s.name: d.relative_to(root).as_posix() for s, d in plan}
    assert got == {
        "6100041468 2026-02-08.pdf": "Cost center(1)/6100041468 2026-02-08.pdf",
        "153 2026-10-29.pdf": "Cost center(1)/153 2026-10-29（疑似重复）.pdf",
        "26107 2026-11-03.pdf": "DURMA(1)/sub/26107 2026-11-03.pdf",
    }
    assert "PUR-" not in got["153 2026-10-29.pdf"]           # 不写凭证号，免得被当成已录
    results = unentered.apply_moves(plan)
    assert all(not err for *_x, err in results)
    assert done.exists() and ok_nr.exists() and top.exists()  # 已录、录成功没改名、根目录下的都不动
    assert not fail.exists() and (root / "Cost center(1)" / fail.name).exists()
    # 再跑一次：已挪出的不再挪第二次
    plan2, _ = unentered.from_batch(root, record, rows)
    assert plan2 == []


def test_earlier_batch_entered_files_stay(tmp_path):
    """前几批录成功、没改名的票：已录台账里有，就不能当成没录挪走。"""
    root = tmp_path / "r"
    earlier = _pdf(root / "Cost center" / "156 2026-11-17.pdf")
    fail = _pdf(root / "Cost center" / "X 2026-11-01.pdf")
    ledger = {"entries": [{"invoice_no": "156", "source_pdf": str(earlier)}]}
    plan, _ = unentered.from_batch(root, {"completed": True, "results": []}, {},
                                   entered=unentered.entered_paths(ledger))
    assert [s for s, _d in plan] == [fail]


def test_existing_suffix_takes_next_number(tmp_path):
    root = tmp_path / "r"
    _pdf(root / "Cost center" / "A 2026-11-01.pdf")
    (root / "Cost center(1)").mkdir()
    plan = unentered.plan_moves(root)
    assert [d.parent.name for _s, d in plan] == ["Cost center(2)"]


def test_not_completed_batch_moves_nothing(tmp_path):
    root = tmp_path / "r"
    _pdf(root / "Cost center" / "A 2026-11-01.pdf")
    plan, reason = unentered.from_batch(root, {"completed": False, "results": []}, {})
    assert plan == [] and "没有正常跑完" in reason
    plan, reason = unentered.from_batch(root, {"results": []}, {})   # 旧格式记录没有 completed
    assert plan == [] and reason

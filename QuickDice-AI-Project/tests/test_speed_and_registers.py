"""2026-11-23 用户要求：录票提速、Stock Group 点输入框选择并核对、单位登记表、告警实时（离线，不碰 ERP）。"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))


@pytest.fixture
def erp(monkeypatch):
    import erp_entry
    monkeypatch.setattr(erp_entry, "log", lambda *_: None)
    return erp_entry


def test_which_group(erp):
    assert erp._which_group("Services") == "Services"
    assert erp._which_group("20Goods") == "Goods"
    assert erp._which_group("Goods2") == "Goods2"
    assert erp._which_group("") is None


def test_group_matches_tolerates_edge_noise_but_not_other_group(erp):
    assert erp.group_matches("Material", "Material")
    assert erp.group_matches("20Goods", "Goods")                     # 实测 OCR 截图边缘多认出字符
    assert not erp.group_matches("Goods2", "Goods")
    assert not erp.group_matches("Services", "Material")
    assert not erp.group_matches("", "Material")


def test_set_group_moves_by_keys_and_corrects_by_ocr(erp, monkeypatch):
    # Stock Group 是纯下拉框（用户 2026-11-23）：只能上下键 / 点选。空框从第一行 Goods 往下数
    moves = []
    monkeypatch.setattr(erp, "activate", lambda *a, **k: None)
    monkeypatch.setattr(erp._GUARD, "check", lambda *a, **k: None)
    monkeypatch.setattr(erp, "_pick_group", lambda n: moves.append(n))
    reads = iter(["Goods2", "Material"])                   # 第 1 次少移了一行，选成 Goods2
    monkeypatch.setattr(erp, "read_group_text", lambda: next(reads))
    assert erp.set_group(object(), "Material") == "Material"
    assert moves == [7, 1]                                 # 第 2 次从 Goods2 再往下 1 行
    moves.clear()
    arrows = []
    monkeypatch.setattr(erp, "_arrow_group", lambda g: arrows.append(g))
    reads2 = iter(["Services", "Services", "Services"])
    monkeypatch.setattr(erp, "read_group_text", lambda: next(reads2))
    with pytest.raises(RuntimeError, match="不上传"):          # 旧方法后 OCR 明确读到别的分组：停
        erp.set_group(object(), "Material")
    assert moves == [7, 6] and arrows == ["Material"]
    reads3 = iter(["Services", "Services", "M@#"])               # 旧方法后 OCR 认不出字：按旧方法结果继续
    monkeypatch.setattr(erp, "read_group_text", lambda: next(reads3))
    assert erp.set_group(object(), "Material") == "Material"


def test_other_details_rewrites_only_wrong_fields(erp, monkeypatch):
    monkeypatch.setattr(erp.time, "sleep", lambda s: None)
    monkeypatch.setattr(erp, "read_date", lambda f, x, y: {170: "19-Oct-2026", 420: "20-Oct-2026"}[x])
    monkeypatch.setattr(erp, "read_near", lambda f, x, y: {111: "L00297 Purchase", 174: ""}[y])
    rewritten = []
    monkeypatch.setattr(erp, "set_date", lambda *a, **k: rewritten.append(a[5]))
    monkeypatch.setattr(erp, "set_field", lambda *a, **k: rewritten.append(a[4]))
    erp.verify_other_details(None, [(170, 111, "19-Oct-2026", "生效日期"), (420, 111, "19-Oct-2026", "到期日期")],
                             [(900, 111, "L00297", "采购科目"), (900, 174, "Z-0016", "成本中心")])
    assert rewritten == ["到期日期", "成本中心"]


def test_unit_register_printed_then_reused(tmp_path, monkeypatch):
    from quickdice.erp import units
    reg = tmp_path / "unit-register.json"
    asked = []

    def fake_infer(lines, **kw):
        asked.append([l["description"] for l in lines])
        return ["LOT" for _ in lines]
    monkeypatch.setattr(units, "infer", fake_infer)
    first = [{"description": "Cement 50KG", "unit": "BAG"},
             {"description": "Transport charges", "unit": ""}]
    units.fill(first, register_file=reg, invoice="A")
    assert asked == [["Transport charges"]] and first[1]["unit"] == "LOT"
    data = json.loads(reg.read_text(encoding="utf-8"))
    assert data["CEMENT 50KG"]["source"] == "printed" and data["TRANSPORT CHARGES"]["source"] == "inferred"
    # 下一张：同样的描述直接查表，不再问模型
    second = [{"description": "cement 50kg", "unit": ""}, {"description": "Transport  charges", "unit": ""}]
    units.fill(second, register_file=reg, invoice="B")
    assert asked == [["Transport charges"]]
    assert [l["unit"] for l in second] == ["BAG", "LOT"]
    assert all(l["unit_source"] == "register" for l in second)


def test_unit_register_printed_overrides_inferred(tmp_path, monkeypatch):
    from quickdice.erp import units
    reg = tmp_path / "unit-register.json"
    monkeypatch.setattr(units, "infer", lambda lines, **kw: ["PCS" for _ in lines])
    units.fill([{"description": "Valve 2in", "unit": ""}], register_file=reg)
    units.fill([{"description": "Valve 2in", "unit": "SET"}], register_file=reg)
    data = json.loads(reg.read_text(encoding="utf-8"))
    assert data["VALVE 2IN"]["unit"] == "SET" and data["VALVE 2IN"]["source"] == "printed"
    # 推断值不能覆盖票面印过的
    units._remember(data, {"description": "Valve 2in"}, "PCS", "inferred")
    assert data["VALVE 2IN"]["unit"] == "SET"


def test_prune_alert_queue_is_real_time(tmp_path):
    from datetime import datetime
    from quickdice.ui.alerts import prune_queue
    root = tmp_path / "invoices"
    root.mkdir()
    (root / "000097 2026-10-19.pdf").write_bytes(b"%PDF")
    (root / "PUR-2026-019903=1019=000094.pdf").write_bytes(b"%PDF")
    queue = tmp_path / "pending.jsonl"
    rows = [
        {"created": "2026-11-23T10:00:00", "level": "需要人工介入", "title": "000097 2026-10-19.pdf", "detail": "x"},
        {"created": "2026-11-23T10:05:00", "level": "需要人工介入", "title": "000097 2026-10-19.pdf", "detail": "x"},
        {"created": "2026-11-23T10:00:00", "level": "需要人工介入", "title": "000094 2026-10-19.pdf", "detail": "已录改名"},
        {"created": "2026-11-23T10:00:00", "level": "需要人工介入", "title": "有上次遗留的告警", "detail": "上次还有 22 条"},
        {"created": "2026-11-20T10:00:00", "level": "需要看看", "title": "ERP 连不上", "detail": "旧"},
        {"created": "2026-11-23T09:00:00", "level": "需要看看", "title": "ERP 连不上", "detail": "新"},
    ]
    queue.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    kept = prune_queue(queue, root, now=datetime(2026, 11, 23, 12, 0))
    assert [(k["title"], k["detail"]) for k in kept] == [("000097 2026-10-19.pdf", "x"), ("ERP 连不上", "新")]
    assert kept[0]["created"] == "2026-11-23T10:05:00"
    assert len(queue.read_text(encoding="utf-8").splitlines()) == 2

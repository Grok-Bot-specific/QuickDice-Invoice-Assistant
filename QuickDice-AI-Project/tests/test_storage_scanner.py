from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
import shutil
import pytest

from quickdice.domain import CompanyConfig, StockRule
from quickdice.scanner import PROJECT_ROOT, mirrored_path, scan_invoices, validate_output
from quickdice.storage import Store


def make_tasks(tmp_path, store, company):
    root = tmp_path / "invoices"
    folder = root / "batch" / "PROJECT A"
    folder.mkdir(parents=True)
    (folder / "first.PDF").write_bytes(b"unique pdf content 1")
    (folder / "second.pdf").write_bytes(b"unique pdf content 2")
    (folder / "ignored.txt").write_text("ignore")
    invoices = scan_invoices(root)
    store.enqueue(company, root, invoices)
    return root, invoices, store.tasks(company)


def stock_rules(store, company, start="GS0001"):
    return [StockRule(r["name"], False, "Material", start) if r["name"] == "Goods"
            else StockRule(r["name"]) for r in store.stock_rules(company)]


def test_recursive_parent_and_relative_mirror(tmp_path, store, company):
    root, invoices, _ = make_tasks(tmp_path, store, company)
    assert len(invoices) == 2
    assert invoices[0].cost_center_candidate == "PROJECT A"
    assert invoices[0].relative_path == Path("batch/PROJECT A/first.PDF")
    output = mirrored_path(tmp_path / "result", invoices[0].relative_path, ".dryrun.xlsx")
    assert output == (tmp_path / "result/batch/PROJECT A/first.PDF.dryrun.xlsx").resolve()
    with pytest.raises(ValueError):
        mirrored_path(tmp_path / "result", Path("../escape.pdf"), ".xlsx")


def test_deep_tree_root_pdf_and_empty_folder(tmp_path):
    root = tmp_path / "invoices"
    root.mkdir()
    assert scan_invoices(root) == []
    (root / "root.pdf").write_bytes(b"a")
    folder = root.joinpath(*[f"d{i}" for i in range(15)])
    folder.mkdir(parents=True)
    (folder / "deep.pdf").write_bytes(b"b")
    rows = scan_invoices(root)
    assert {row.cost_center_candidate for row in rows} == {"invoices", "d14"}


@pytest.mark.parametrize("folder", ["Screenshots", "Sample-Invoices", "Reference-Data", "Excel-Template", "Requirements"])
def test_original_folders_rejected_as_output(tmp_path, folder):
    with pytest.raises(ValueError):
        validate_output(PROJECT_ROOT / folder / "generated", tmp_path / "invoices")


def test_overlapping_input_output_rejected(tmp_path):
    with pytest.raises(ValueError):
        validate_output(tmp_path / "invoices/result", tmp_path / "invoices")
    with pytest.raises(ValueError):
        validate_output(tmp_path, tmp_path / "invoices")
    assert validate_output(tmp_path / "results", tmp_path / "invoices") == (tmp_path / "results").resolve()


def test_rescan_idempotent_and_duplicate_copy_is_paused(tmp_path, store, company):
    root, invoices, tasks = make_tasks(tmp_path, store, company)
    assert store.enqueue(company, root, invoices) == 0
    shutil.copyfile(invoices[0].source, invoices[0].source.parent / "copied.pdf")
    assert store.enqueue(company, root, scan_invoices(root)) == 1
    duplicate = [t for t in store.tasks(company) if t["status"] == "DUPLICATE"]
    assert len(duplicate) == 1 and duplicate[0]["error_code"] == "DUPLICATE_INVOICE"


def test_company_isolation_and_persistent_config(store, company):
    other = store.company("OTHER")
    config = CompanyConfig(invoice_root="C:/unique-company-a")
    store.save_config(company, config)
    assert store.config(other).invoice_root == ""
    store.save_stock_rules(company, stock_rules(store, company))
    assert not store.stock_rules(company)[0]["enabled"]
    assert store.stock_rules(other)[0]["enabled"]
    assert Store(store.path).config(company).invoice_root == "C:/unique-company-a"
    assert store.company("test company") == company


def test_code_reservation_survives_restart_and_retry(tmp_path, store, company):
    _, _, tasks = make_tasks(tmp_path, store, company)
    store.save_stock_rules(company, stock_rules(store, company))
    first = store.allocate_stock(company, tasks[0]["id"], "1", "Goods")
    assert first == ("Material", "GS0001")
    reopened = Store(store.path)
    assert reopened.allocate_stock(company, tasks[0]["id"], "1", "Goods") == first
    with pytest.raises(ValueError, match="不能更换"):
        reopened.allocate_stock(company, tasks[0]["id"], "1", "Services")
    assert reopened.allocate_stock(company, tasks[0]["id"], "2", "Goods") == ("Material", "GS0002")
    reopened.save_stock_rules(company, stock_rules(reopened, company, "GS0100"))
    assert reopened.allocate_stock(company,tasks[0]['id'],'1','Goods')==first
    assert reopened.allocate_stock(company,tasks[0]['id'],'3','Goods')==('Material','GS0100')
    with pytest.raises(ValueError,match='占用|使用'):
        reopened.save_stock_rules(company,stock_rules(reopened,company,'GS0001'))


def test_concurrent_allocations_and_idempotency(tmp_path, store, company):
    _, _, tasks = make_tasks(tmp_path, store, company)
    store.save_stock_rules(company, stock_rules(store, company))
    task_id = tasks[0]["id"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        values = list(pool.map(lambda i: store.allocate_stock(company, task_id, str(i), "Goods")[1], range(20)))
        same = list(pool.map(lambda _: store.allocate_stock(company, task_id, "same", "Goods")[1], range(8)))
    assert len(set(values)) == 20
    assert len(set(same)) == 1
    assert store.stock_rules(company)[0]["next_offset"] == 21


def test_enabled_group_does_not_allocate_and_company_guard(tmp_path, store, company):
    _, _, tasks = make_tasks(tmp_path, store, company)
    assert store.allocate_stock(company, tasks[0]["id"], "1", "Goods") == ("Goods", "")
    other = store.company("OTHER")
    with pytest.raises(ValueError, match="不属于"):
        store.allocate_stock(other, tasks[0]["id"], "2", "Goods")


def test_collision_across_groups_is_reported(tmp_path, store, company):
    _, _, tasks = make_tasks(tmp_path, store, company)
    rules = stock_rules(store, company)
    rules = [StockRule("Services", False, "Material", "GS0001") if r.name == "Services" else r for r in rules]
    with pytest.raises(ValueError,match='冲突'):store.save_stock_rules(company,rules)
    store.save_stock_rules(company,stock_rules(store,company))
    with store.connection() as db:db.execute("UPDATE stock_rules SET enabled=0,replacement='Material',start_code='GS0001' WHERE company_id=? AND name='Services'",(company,))
    store.allocate_stock(company, tasks[0]["id"], "1", "Goods")
    with pytest.raises(ValueError, match="其他分组"):
        store.allocate_stock(company, tasks[0]["id"], "2", "Services")


def test_state_guard_and_interrupted_recovery(tmp_path, store, company):
    _, _, tasks = make_tasks(tmp_path, store, company)
    task_id = tasks[0]["id"]
    with pytest.raises(ValueError):
        store.transition(task_id, "SIMULATED", "invalid")
    store.transition(task_id, "RUNNING", "start")
    assert Store(store.path).recover_interrupted() == 1
    assert store.task(task_id)["status"] == "PAUSED"
    assert any(e["code"] == "INTERRUPTED" for e in store.events(company))


def test_invalid_replacement_is_atomic(store, company):
    rules = stock_rules(store, company)
    rules = [replace(r, replacement="UNKNOWN") if r.name == "Goods" else r for r in rules]
    with pytest.raises(ValueError):
        store.save_stock_rules(company, rules)
    assert store.stock_rules(company)[0]["enabled"] == 1

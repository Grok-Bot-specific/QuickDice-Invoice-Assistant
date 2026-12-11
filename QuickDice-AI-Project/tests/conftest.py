from pathlib import Path
import os
import sys
import pytest

# Keep automated Qt tests independent of desktop focus and Windows UIA/COM hooks.
# Native visual verification is performed separately by scripts/gui_qa.py.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QUICKDICE_NO_AI_DATE", "1")      # 测试不发日期兜底的模型调用（R-83）
sys.path.insert(0, str(Path(__file__).resolve().parent))

from quickdice.storage import Store


@pytest.fixture(autouse=True)
def _isolated_recognition_ledger(tmp_path: Path, monkeypatch):
    """每个测试用自己的「已识别台账」。

    recognition_ledger.LEDGER 默认指向 <项目>/data/recognized-invoices.json；
    不隔离的话，跑 fast_batch 测试会把假 SHA 写进用户真实台账（2026-11-22 发现）。
    """
    from quickdice import recognition_ledger
    from quickdice.erp import ledger
    monkeypatch.setattr(recognition_ledger, "LEDGER", tmp_path / "recognized-invoices.json")
    # 已录台账同理：按公司分的文件也落在 tmp_path/companies/ 下，不碰真实 data/
    monkeypatch.setattr(ledger, "DEFAULT_LEDGER", tmp_path / "invoice-ledger.json")
    monkeypatch.delenv("QUICKDICE_LEDGER", raising=False)
    # 单位登记表（R-59）同理，不写进真实 data/
    from quickdice.erp import units
    monkeypatch.setattr(units, "register_path", lambda company_name=None: tmp_path / "unit-register.json")
    # 人工核对记录（确认 / 更正）同理
    from quickdice.erp import manual_review
    monkeypatch.setattr(manual_review, "review_path", lambda company_name=None: tmp_path / "manual-review.json")


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "data" / "test.sqlite3")


@pytest.fixture
def company(store: Store) -> int:
    return store.company("TEST COMPANY")

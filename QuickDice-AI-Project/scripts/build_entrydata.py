"""从识别产物生成 ERP 录入数据（ERP-ENTRY-DATA.json）。

GUI 的「AI 识别」跑完会自动 rebuild，但 rebuild 取 reference_root 依赖配置页输入框；
脚本版直接读公司配置，避免"未配置台账目录 → 供应商全判新"。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from quickdice.erp import entrydata  # noqa: E402
from quickdice.storage import Store  # noqa: E402
from quickdice.paths import DATA_DIR, current_company_id  # noqa: E402

COMPANY = int(current_company_id() or 0)

store = Store(DATA_DIR / "quickdice.sqlite3")
config = store.config(COMPANY)
print("reference_root:", config.reference_root or "(未配置)")
# 必须和界面一样带上全部规则：2026-12-03 通宵用本脚本生成时只传了台账目录，
# 结果分组没替换、商品编码没发号、跨月票凭证日期写错（R-49 / R-52 / R-55）
rows = entrydata.build(
    reference_root=config.reference_root or None, company_id=COMPANY, stock_rules=store.stock_rules(COMPANY),
    period=config.period, target_month=config.target_month, invoice_root=config.invoice_root or None,
    company_vat=config.company_vat or None, use_cost_center=config.use_cost_center,
    **({"extraction_root": config.output_root} if config.output_root else {}))
print(f"生成 {len(rows)} 张")
for key, entry in rows.items():
    lines = entry.get("lines") or []
    status = entry.get("supplier_status") or ("existing" if entry.get("supplier_account") else "new")
    print(f"  {key:<18} 供应商={(entry.get('supplier_name') or '')[:26]:<26} {status:<9} "
          f"日期={entry.get('invoice_date')} 行数={len(lines)} 问题={entry.get('issues') or '-'}")
print("输出:", entrydata.DEFAULT_OUT)

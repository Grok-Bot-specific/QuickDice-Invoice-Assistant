"""核对/纠错台账（支持断点续跑、跳过已通过、重跑失败票）。"""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from typing import Any

from .models import InspectResult
from .paths import atomic_write_text


class InspectLedger:
    """按输出目录保存核对台账 JSON（走原子写入，兼容任意盘符）。"""

    def __init__(self, output_dir: Path | str):
        self.path = Path(output_dir) / "inspect-ledger.json"

    def load(self) -> dict[str, dict[str, Any]]:
        if not self.path.is_file():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def record(self, result: InspectResult) -> None:
        records = self.load()
        key = result.voucher_no or Path(result.pdf_path).name
        records[key] = {
            "voucher_no": result.voucher_no,
            "invoice_no": result.invoice_no,
            "pdf_path": result.pdf_path,
            "mode": result.mode,
            "overall_status": result.overall_status,
            "mismatch_count": result.mismatch_count(),
            "fixed_count": result.fixed_count(),
            "line_retry_count": result.line_retry_count,
            "saved_to_erp": result.saved_to_erp,
            "error": result.error,
            "checked_at": result.checked_at or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        atomic_write_text(self.path, json.dumps(records, ensure_ascii=False, indent=2))

    def is_passed(self, key: str) -> bool:
        rec = self.load().get(key)
        return bool(rec and rec.get("overall_status") in ("通过", "已自动纠错"))

"""发布台账（支持断点续跑、自动跳过已发布票、重跑未通过或失败票）。"""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from typing import Any

from .models import ReleaseResult
from .paths import atomic_write_text


class ReleaseLedger:
    """按输出目录保存发布台账 JSON（走原子写入，兼容任意盘符）。"""

    def __init__(self, output_dir: Path | str):
        self.path = Path(output_dir) / "release-ledger.json"

    def load(self) -> dict[str, dict[str, Any]]:
        if not self.path.is_file():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def record(self, result: ReleaseResult) -> None:
        records = self.load()
        key = result.voucher_no or Path(result.pdf_path).name
        records[key] = {
            "voucher_no": result.voucher_no,
            "invoice_no": result.invoice_no,
            "pdf_path": result.pdf_path,
            "overall_status": result.overall_status,
            "mismatch_count": result.mismatch_count(),
            "released": result.released,
            "already_released": result.already_released,
            "error": result.error,
            "checked_at": result.checked_at or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        atomic_write_text(self.path, json.dumps(records, ensure_ascii=False, indent=2))

    def is_released(self, key: str) -> bool:
        rec = self.load().get(key)
        return bool(rec and rec.get("overall_status") in ("已发布", "已发布(跳过)"))

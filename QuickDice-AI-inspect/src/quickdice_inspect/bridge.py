"""复用桥接层：按需挂载录票项目（同一上级文件夹里的 QuickDice-AI-Project）的模块、识别产物与 API Key。

不复制旧项目代码，避免维护两份逻辑；等本项目完善后可直接并入主仓库。
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import sys
from typing import Any


@dataclass(frozen=True)
class ReuseStatus:
    project_dir: Path
    src_available: bool
    scripts_available: bool
    data_dir: Path
    output_dir: Path


class QuickDiceBridge:
    """安全加载 QuickDice-AI-Project 的可复用模块。"""

    def __init__(self, project_dir: Path | str):
        self.project_dir = Path(project_dir)
        self.src_dir = self.project_dir / "src"
        self.scripts_dir = self.project_dir / "scripts"
        self.data_dir = self.project_dir / "data"
        self.output_dir = self.project_dir / "output"

    def status(self) -> ReuseStatus:
        return ReuseStatus(
            project_dir=self.project_dir,
            src_available=self.src_dir.is_dir(),
            scripts_available=self.scripts_dir.is_dir(),
            data_dir=self.data_dir,
            output_dir=self.output_dir,
        )

    def ensure_importable(self) -> bool:
        """把 QuickDice-AI-Project 的 src 与 scripts 挂到 sys.path。"""
        ok = False
        for d in (self.src_dir, self.scripts_dir):
            if d.is_dir():
                text = str(d)
                if text not in sys.path:
                    sys.path.insert(0, text)
                ok = True
        return ok

    def import_module(self, module_name: str) -> Any | None:
        self.ensure_importable()
        try:
            return __import__(module_name, fromlist=["*"])
        except Exception:
            return None

    def load_entry_data(self) -> dict[str, dict]:
        """读取 QuickDice-AI-Project 已生成的 ERP-ENTRY-DATA.json（如有）。"""
        import json

        path = self.output_dir / "ERP-ENTRY-DATA.json"
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def screen_problem(self) -> str:
        """屏幕分辨率 / 缩放不对时返回中文说明：点击位置是按固定屏幕标定的，不对就会点错按钮。"""
        mod = self.import_module("quickdice.erp.selfcheck")
        return mod.screen_problem() if mod is not None and hasattr(mod, "screen_problem") else ""

    def company_ids(self) -> list[str]:
        """录票数据库里已建的公司编号（按编号排序；读不到返回空列表）。"""
        import sqlite3

        db = self.data_dir / "quickdice.sqlite3"
        if not db.is_file():
            return []
        try:
            con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
            try:
                rows = con.execute("SELECT id FROM companies ORDER BY id").fetchall()
            finally:
                con.close()
            return [str(r[0]) for r in rows]
        except Exception:
            return []

    def default_company_id(self) -> str:
        """当前公司编号，不写死：环境变量 QUICKDICE_COMPANY_ID → 录票当前公司（须在数据库里存在）→ 数据库第一个公司。"""
        env = (os.environ.get("QUICKDICE_COMPANY_ID") or "").strip()
        if env:
            return env
        ids = self.company_ids()
        paths_mod = self.import_module("quickdice.paths")
        current = ""
        if paths_mod is not None and callable(getattr(paths_mod, "current_company_id", None)):
            try:
                current = str(paths_mod.current_company_id() or "").strip()
            except Exception:
                current = ""
        if current and (not ids or current in ids):
            return current
        return ids[0] if ids else current

    def ensure_company_env(self) -> str:
        """让录票模块（erp_entry 等）读到同一个公司编号；已设置的环境变量不覆盖。"""
        cid = self.default_company_id()
        if cid:
            os.environ.setdefault("QUICKDICE_COMPANY_ID", cid)
        return cid

    def get_api_key(self, provider: str = "gemini", company_id: str | None = None) -> str:
        """复用 QuickDice-AI-Project 在 Windows 凭据管理器中的 API Key。"""
        creds = self.import_module("quickdice.vision.credentials")
        if creds is None:
            return ""
        vault_cls = getattr(creds, "WindowsVault", None)
        if vault_cls is None:
            return ""
        cid = str(company_id) if company_id else self.default_company_id()
        try:
            return vault_cls(self.data_dir).get(cid, provider) or ""
        except Exception:
            return ""

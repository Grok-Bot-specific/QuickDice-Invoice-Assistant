"""统一路径与文件写入工具。

为什么有这个模块：
E 盘是 exFAT，Python 的 `open(path, "a")` 和 `Path.write_text()` 对**已存在**
的文件会 Permission denied（2026-11-20 实测 9 项里 2 项失败），但：
  · 新建文件 —— 正常
  · 删除后重命名（原子替换）—— 正常
  · SQLite 自己的文件 API —— 正常（5 轮连续写入实测通过）
  · os.open(path, O_APPEND) 低层追加 —— 正常

所以数据的默认位置统一放 E 盘（用户 2026-11-20 明确要求：任何修改都存 E 盘，
不要存 C 盘），写文件时按上面三条能力挑选正确的写法：
  · 结构化数据（JSON）→ 先写临时文件再原子替换（atomic_write_text）
  · 日志/时间线     → append_text（走 os.open）
  · 数据库          → SQLite 原生即可
"""
from __future__ import annotations

import os
from pathlib import Path

# 项目根：本文件位于 <root>/src/quickdice/paths.py
PROJECT_ROOT = Path(__file__).resolve().parents[2]

DATA_DIR = Path(os.environ.get("QUICKDICE_DATA_DIR") or PROJECT_ROOT / "data")
OUTPUT_DIR = Path(os.environ.get("QUICKDICE_OUTPUT_DIR") or PROJECT_ROOT / "output")


def default_extraction_dir() -> Path:
    """识别产物根（output_root/company-*/phase2ba3-ai/**）的默认值：套件文件夹旁边的 QuickDiceOutput。

    R-37：识别产物与项目同盘；真正的位置由界面里每个公司的 output_root 决定，
    这里只是命令行 / 生成数据时的默认值，集中放一处。不写死盘符。
    """
    return Path(os.environ.get("QUICKDICE_EXTRACTION_DIR") or PROJECT_ROOT.parents[1] / "QuickDiceOutput")


EXTRACTION_DIR = default_extraction_dir()


def current_company_name(explicit: object = None) -> str:
    """当前公司名：显式传入 > 环境变量 QUICKDICE_COMPANY（batch_entry 会设） > ""。"""
    if explicit not in (None, ""):
        return str(explicit).strip()
    return (os.environ.get("QUICKDICE_COMPANY") or "").strip()


def company_dir(base: Path | str, company_name: str) -> Path:
    """某公司的台账目录：<base>/companies/<可读名>-<名称哈希前 8 位>。

    台账必须跟公司名绑定（2026-11-22 用户要求）：换了公司就换一套台账，
    不能让 B 公司用 A 公司的「已识别 / 已录」记录。按名称（忽略大小写和首尾空白）算哈希，
    与数据库 id 无关——同名公司删了重建，台账仍能对上。
    """
    import hashlib
    import re
    key = " ".join(str(company_name).split()).casefold()
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]
    readable = re.sub(r"[^0-9A-Za-z]+", "-", key).strip("-")[:40] or "company"
    return Path(base) / "companies" / f"{readable}-{digest}"


def company_file(legacy: Path | str, company_name: str | None) -> Path:
    """按公司取台账文件路径；第一次用时把旧的全局台账迁过来。

    legacy：原来的全局文件（如 data/recognized-invoices.json）。公司名为空时原样返回它（兼容）。
    迁移规则：公司文件不存在且全局文件存在 → 复制一份给这家公司，并把全局文件改名为
    `<名>.migrated-to-<公司目录名>`，避免下一家公司再继承同一份。迁移失败就退回读全局文件，不中断业务。
    """
    legacy = Path(legacy)
    if not company_name:
        return legacy
    target = company_dir(legacy.parent, company_name) / legacy.name
    if target.exists() or not legacy.exists():
        return target
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if not atomic_write_text(target, legacy.read_text(encoding="utf-8")):
            return legacy
        legacy.replace(legacy.with_name(f"{legacy.name}.migrated-to-{target.parent.name}"))
    except OSError:
        return legacy if not target.exists() else target
    return target


def _company_row(sql: str, args: tuple = ()) -> str:
    """只读查 companies 表的一个值；没有数据库、没有账套都返回空串（不瞎猜）。"""
    import sqlite3
    db = Path(DATA_DIR) / "quickdice.sqlite3"
    if not db.is_file():
        return ""
    try:
        con = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
        try:
            row = con.execute(sql, args).fetchone()
        finally:
            con.close()
    except sqlite3.Error:
        return ""
    return str(row[0] or "") if row else ""


def _latest_company_id() -> str:
    """最近改过配置的账套 id。"""
    return _company_row("SELECT id FROM companies ORDER BY updated_at DESC, id LIMIT 1")


def current_company_label() -> str:
    """当前账套的公司名（给识别提示用，告诉模型谁是买方）；没有账套返回空串。"""
    return _company_row("SELECT name FROM companies WHERE id=?", (current_company_id(),))


def current_company_vat() -> str:
    """本公司自己的 VAT（用来分清买方和卖方）：环境变量 QUICKDICE_COMPANY_VAT > 当前账套配置；没填就是空。

    以前这里写死了一家公司的号，换客户部署会拿错（2026-12-03 去掉）。
    """
    env = (os.environ.get("QUICKDICE_COMPANY_VAT") or "").strip()
    if env:
        return env
    import json
    try:
        config = json.loads(_company_row("SELECT config FROM companies WHERE id=?", (current_company_id(),)) or "{}")
    except ValueError:
        return ""
    return str(config.get("company_vat") or "").strip()


def current_company_id(explicit: object = None) -> str:
    """取当前账套 id：显式传入 > 环境变量 QUICKDICE_COMPANY_ID > 数据库里最近改过配置的账套。

    凭据（API Key）按公司 id 存；以前各模块写死 "2"，换账套就读不到 Key（A6）。
    跑批时 batch_entry 会把真实 id 写进环境变量，数据库只是兜底。
    """
    if explicit not in (None, ""):
        return str(explicit)
    return (os.environ.get("QUICKDICE_COMPANY_ID") or "").strip() or _latest_company_id()


def ensure_dirs() -> None:
    """确保数据与产物目录存在（幂等）。"""
    for d in (DATA_DIR, OUTPUT_DIR):
        try:
            d.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass


def append_text(path: Path | str, text: str) -> bool:
    """追加一行文本。E 盘上必须走 os.open，Python 的 open('a') 会失败。"""
    p = Path(path)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o666)
    except OSError:
        return False
    try:
        os.write(fd, text.encode("utf-8"))
        return True
    except OSError:
        return False
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def atomic_write_text(path: Path | str, text: str) -> bool:
    """写文本：先写临时文件再替换。E 盘上不能直接覆盖已存在文件。"""
    p = Path(path)
    tmp = p.with_suffix(p.suffix + ".tmp")
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(text, encoding="utf-8")
        if p.exists():
            try:
                p.unlink()
            except OSError:
                pass
        tmp.replace(p)
        return True
    except OSError:
        return False

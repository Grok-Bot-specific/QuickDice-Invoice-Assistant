"""SQLite repositories. Each operation owns its connection for worker safety."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Iterator
from uuid import uuid4

from .domain import CompanyConfig, DEFAULT_GROUPS, StockRule, TaskStatus, increment_code
from .errors import ErrorCode, RecoveryRule, default_rule
from . import sequence_rules


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


SCHEMA = """
CREATE TABLE IF NOT EXISTS companies (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE UNIQUE,
    config TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS stock_rules (
    company_id INTEGER NOT NULL REFERENCES companies(id), name TEXT NOT NULL,
    enabled INTEGER NOT NULL, replacement TEXT NOT NULL, start_code TEXT NOT NULL,
    next_offset INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(company_id, name)
);
CREATE TABLE IF NOT EXISTS stock_rule_archive (
    company_id INTEGER NOT NULL REFERENCES companies(id), name TEXT NOT NULL,
    enabled INTEGER NOT NULL, replacement TEXT NOT NULL, start_code TEXT NOT NULL,
    next_offset INTEGER NOT NULL, deleted_at TEXT NOT NULL,
    PRIMARY KEY(company_id, name)
);
CREATE TABLE IF NOT EXISTS recovery_rules (
    company_id INTEGER NOT NULL REFERENCES companies(id), code TEXT NOT NULL,
    strategy TEXT NOT NULL, max_retries INTEGER NOT NULL, enabled INTEGER NOT NULL,
    PRIMARY KEY(company_id, code)
);
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY, company_id INTEGER NOT NULL REFERENCES companies(id),
    scan_root TEXT NOT NULL, source TEXT NOT NULL, relative_path TEXT NOT NULL,
    fingerprint TEXT NOT NULL, cost_center TEXT NOT NULL,
    status TEXT NOT NULL, error_code TEXT NOT NULL DEFAULT '',
    retries INTEGER NOT NULL DEFAULT 0, result TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    UNIQUE(company_id, scan_root, relative_path, fingerprint)
);
CREATE INDEX IF NOT EXISTS task_company_status ON tasks(company_id, status);
CREATE INDEX IF NOT EXISTS task_fingerprint ON tasks(company_id, fingerprint);
CREATE TABLE IF NOT EXISTS code_allocations (
    company_id INTEGER NOT NULL REFERENCES companies(id), mode TEXT NOT NULL CHECK(mode='DRY_RUN'),
    task_id TEXT NOT NULL REFERENCES tasks(id), item_key TEXT NOT NULL,
    original_group TEXT NOT NULL, selected_group TEXT NOT NULL, code TEXT NOT NULL,
    PRIMARY KEY(company_id, mode, task_id, item_key),
    UNIQUE(company_id, mode, code)
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY, company_id INTEGER REFERENCES companies(id),
    task_id TEXT, level TEXT NOT NULL, code TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL, context TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT OR IGNORE INTO metadata VALUES ('schema_version', '1');
"""

TRANSITIONS = {
    "QUEUED": {"RUNNING", "PAUSED"},
    "RUNNING": {"SIMULATED", "ERROR", "PAUSED"},
    "ERROR": {"RECOVERING", "PAUSED", "QUEUED"},
    "RECOVERING": {"QUEUED", "PAUSED"},
    "PAUSED": {"QUEUED"},
    "DUPLICATE": set(),
    "SIMULATED": set(),
}


class Store:
    def __init__(self, path: Path):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript(SCHEMA)
            sequence_rules.initialize(connection)

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=30000")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def companies(self) -> list[dict]:
        with self.connection() as con:
            return [dict(row) for row in con.execute("SELECT id,name FROM companies ORDER BY updated_at DESC,id DESC")]

    def company(self, name: str) -> int:
        name = name.strip()
        if not name or len(name) > 200:
            raise ValueError("请输入 1–200 字符的公司名称")
        with self.connection() as con:
            created = con.execute("INSERT OR IGNORE INTO companies(name,config,updated_at) VALUES (?,?,?)",
                        (name, json.dumps(asdict(CompanyConfig()), ensure_ascii=False), timestamp())).rowcount
            company_id = con.execute("SELECT id FROM companies WHERE name=?", (name,)).fetchone()[0]
            con.execute("UPDATE companies SET updated_at=? WHERE id=?", (timestamp(), company_id))
            # Archived groups stay removed on login. Initial defaults are not history resets.
            for group in DEFAULT_GROUPS:
                existing = con.execute("SELECT name FROM stock_rules WHERE company_id=? AND name=? COLLATE NOCASE", (company_id,group)).fetchone()
                if existing:
                    continue
                archived = con.execute("SELECT * FROM stock_rule_archive WHERE company_id=? AND name=? COLLATE NOCASE", (company_id,group)).fetchone()
                if archived:continue
                con.execute("INSERT INTO stock_rules VALUES (?,?,?,?,?,?)", (company_id,group,
                    archived['enabled'] if archived else 1,archived['replacement'] if archived else '',
                    archived['start_code'] if archived else '',archived['next_offset'] if archived else 0))
            for code in ErrorCode:
                rule = default_rule(code)
                con.execute("INSERT OR IGNORE INTO recovery_rules VALUES (?,?,?,?,?)",
                            (company_id, code, rule.strategy, rule.max_retries, int(rule.enabled)))
            return company_id

    def delete_company(self, company_id: int) -> None:
        """删除一家公司及其配置。仅允许在没有任务/凭证记录时删除，避免孤儿数据。"""
        with self.connection() as con:
            tasks = con.execute("SELECT COUNT(*) FROM tasks WHERE company_id=?", (company_id,)).fetchone()[0]
            if tasks:
                raise ValueError(f"该公司还有 {tasks} 条发票任务，先清空再删除")
            for table in ("stock_rules", "recovery_rules", "stock_rule_versions", "stock_rule_heads",
                          "stock_rule_archive", "code_allocations", "code_allocation_status",
                          "code_allocation_versions", "export_code_reservations", "export_sequence_offsets",
                          "export_printed_codes", "review_code_adoptions"):
                try:
                    con.execute(f"DELETE FROM {table} WHERE company_id=?", (company_id,))
                except Exception:
                    continue
            con.execute("DELETE FROM companies WHERE id=?", (company_id,))

    def config(self, company_id: int) -> CompanyConfig:
        with self.connection() as con:
            row = con.execute("SELECT config FROM companies WHERE id=?", (company_id,)).fetchone()
            if not row:
                raise ValueError("公司不存在")
            raw = json.loads(row[0])
            # 数据库里可能存了当前代码还没认识的键（新加的 company_name/company_vat
            # 落到旧进程上就会 CompanyConfig.__init__() unexpected keyword 直接崩）。
            # 只取 dataclass 认识的字段，未知键忽略，保证向前兼容。
            from dataclasses import fields as _fields
            known = {item.name for item in _fields(CompanyConfig)}
            config = CompanyConfig(**{key: value for key, value in raw.items() if key in known})
            # Rebind only existing directories inside this project's former root.
            # The historical configuration remains unchanged in SQLite until saved.
            from .relocation import relocated
            for field in ('invoice_root','reference_root','output_root','template_path'):
                value=getattr(config,field)
                if value:
                    mapped=relocated(value)
                    if mapped!=Path(value):setattr(config,field,str(mapped))
            return config

    def save_config(self, company_id: int, config: CompanyConfig) -> None:
        config.validate()
        with self.connection() as con:
            con.execute("UPDATE companies SET config=?,updated_at=? WHERE id=?",
                        (json.dumps(asdict(config), ensure_ascii=False), timestamp(), company_id))

    def stock_rules(self, company_id: int) -> list[dict]:
        with self.connection() as con:
            return [dict(row) for row in con.execute("SELECT s.*,COALESCE(h.version,1) AS version FROM stock_rules s LEFT JOIN stock_rule_heads h ON h.company_id=s.company_id AND h.name=s.name WHERE s.company_id=? ORDER BY s.rowid", (company_id,))]

    def preview_stock_rules(self,company_id,rules):
        with self.connection() as con:return sequence_rules.validate(con,company_id,rules)

    def archived_stock_rule(self, company_id: int, name: str) -> dict | None:
        with self.connection() as con:
            row = con.execute("SELECT * FROM stock_rule_archive WHERE company_id=? AND name=? COLLATE NOCASE",
                              (company_id, name)).fetchone()
            return dict(row) if row else None

    def save_stock_rules(self, company_id: int, rules: list[StockRule], *, remove_missing: bool = False) -> None:
        names = [rule.name for rule in rules]
        with self.connection() as con:
            con.execute("BEGIN IMMEDIATE")
            sequence_rules.validate(con,company_id,rules)
            for rule in rules:
                previous = con.execute("SELECT * FROM stock_rules WHERE company_id=? AND name=?",
                                       (company_id, rule.name)).fetchone()
                if previous is None:
                    previous = con.execute("SELECT * FROM stock_rule_archive WHERE company_id=? AND name=? COLLATE NOCASE",
                                           (company_id, rule.name)).fetchone()
                offset=sequence_rules.apply(con,company_id,rule,previous)
                con.execute("""INSERT INTO stock_rules(company_id,name,enabled,replacement,start_code,next_offset)
                    VALUES (?,?,?,?,?,?) ON CONFLICT(company_id,name) DO UPDATE SET
                    enabled=excluded.enabled,replacement=excluded.replacement,start_code=excluded.start_code,next_offset=excluded.next_offset""",
                            (company_id, rule.name, int(rule.enabled), rule.replacement, rule.start_code,
                             offset))
            if remove_missing:
                existing = con.execute("SELECT * FROM stock_rules WHERE company_id=?", (company_id,)).fetchall()
                for row in existing:
                    if row["name"] in names:
                        continue
                    con.execute("""INSERT INTO stock_rule_archive VALUES (?,?,?,?,?,?,?)
                        ON CONFLICT(company_id,name) DO UPDATE SET enabled=excluded.enabled,
                        replacement=excluded.replacement,start_code=excluded.start_code,
                        next_offset=excluded.next_offset,deleted_at=excluded.deleted_at""",
                        (company_id,row["name"],row["enabled"],row["replacement"],row["start_code"],row["next_offset"],timestamp()))
                    con.execute("DELETE FROM stock_rules WHERE company_id=? AND name=?", (company_id,row["name"]))

    def allocate_stock(self, company_id: int, task_id: str, item_key: str, group: str, *, binding: dict | None = None) -> tuple[str, str]:
        """Atomic allocation. Retried task rows return the original group/code reservation."""
        with self.connection() as con:
            con.execute("BEGIN IMMEDIATE")
            old = con.execute("""SELECT selected_group,code,original_group FROM code_allocations
                WHERE company_id=? AND mode='DRY_RUN' AND task_id=? AND item_key=?""",
                              (company_id, task_id, item_key)).fetchone()
            if old:
                state=con.execute('SELECT status FROM code_allocation_status WHERE company_id=? AND task_id=? AND item_key=?',(company_id,task_id,item_key)).fetchone()
                if state and state[0]!='active':raise ValueError('旧模拟预约已因采用票面/人工 Code 停用，保留审计，不能重新使用')
                if binding is not None:
                    prior=con.execute('SELECT value FROM metadata WHERE key=?',(f'review-bind:{company_id}:{task_id}:{item_key}',)).fetchone()
                    if not prior or json.loads(prior[0])!=binding:raise ValueError('已预约商品内容或识别版本发生变化，需人工关联核对；不消耗新编号')
                if old["original_group"] != group:
                    raise ValueError(f"此任务行已为 {old['original_group']} 预约 GSCode，重试不能更换原分组")
                active=con.execute('SELECT enabled,replacement FROM stock_rules WHERE company_id=? AND name=?',(company_id,group)).fetchone()
                target=con.execute('SELECT enabled FROM stock_rules WHERE company_id=? AND name=?',(company_id,old['selected_group'])).fetchone()
                if not active or active['enabled'] or active['replacement']!=old['selected_group'] or not target or not target['enabled']:
                    raise ValueError('已有 GSCode 预约与当前分组/替代规则不一致或已归档，需人工核对；历史预约保留')
                return old[0], old[1]
            task = con.execute("SELECT company_id FROM tasks WHERE id=?", (task_id,)).fetchone()
            if not task or task[0] != company_id:
                raise ValueError("任务不属于当前公司")
            row = con.execute("SELECT * FROM stock_rules WHERE company_id=? AND name=?",
                              (company_id, group)).fetchone()
            if not row:
                raise ValueError(f"未配置 Stock Group: {group}")
            rule = StockRule(row["name"], bool(row["enabled"]), row["replacement"], row["start_code"])
            rule.validate()
            if rule.enabled:
                return group, ""
            target = con.execute("SELECT enabled FROM stock_rules WHERE company_id=? AND name=?",
                                 (company_id, rule.replacement)).fetchone()
            if not target or not target[0]:
                raise ValueError("替代 Stock Group 未启用")
            code = increment_code(rule.start_code, row["next_offset"])
            if con.execute('SELECT 1 FROM review_code_adoptions WHERE company_id=? AND code=? LIMIT 1',(company_id,code)).fetchone():raise ValueError(f'GSCode {code} 已被票面/人工 Code 使用，需配置新的未来起点')
            version=sequence_rules.ensure_head(con,company_id,row)
            try:
                con.execute("INSERT INTO code_allocations VALUES (?,'DRY_RUN',?,?,?,?,?)",
                            (company_id, task_id, item_key, group, rule.replacement, code))
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"GSCode {code} 已被本公司其他分组占用，请检查起始编号") from exc
            con.execute("UPDATE stock_rules SET next_offset=next_offset+1 WHERE company_id=? AND name=?",
                        (company_id, group))
            con.execute('UPDATE stock_rule_versions SET next_offset=? WHERE company_id=? AND name=? AND version=?',(row['next_offset']+1,company_id,group,version))
            con.execute('INSERT INTO code_allocation_versions VALUES (?,?,?,?,?)',(company_id,task_id,item_key,group,version))
            if binding is not None:con.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)',(f'review-bind:{company_id}:{task_id}:{item_key}',json.dumps(binding,sort_keys=True)))
            return rule.replacement, code

    def adopt_review_code(self,company_id,task_id,item_key,revision,source,code,reviewer):
        """Explicit reviewed adoption; immutable old allocations remain permanently occupied."""
        if source not in ('printed','manual') or not code or not reviewer:raise ValueError('Code 来源及人工核对信息不完整')
        with self.connection() as con:
            if not con.execute('SELECT 1 FROM tasks WHERE id=? AND company_id=?',(task_id,company_id)).fetchone():raise ValueError('任务不属于当前公司')
            con.execute('INSERT OR IGNORE INTO review_code_adoptions VALUES (?,?,?,?,?,?,?,?)',(company_id,task_id,item_key,revision,source,code,reviewer,timestamp()))
            if con.execute('SELECT 1 FROM code_allocations WHERE company_id=? AND task_id=? AND item_key=?',(company_id,task_id,item_key)).fetchone():
                con.execute("INSERT OR IGNORE INTO code_allocation_status VALUES (?,?,?,'voided',?,?)",(company_id,task_id,item_key,'经人工核对采用票面/人工 Code；旧 GSCode 不回收、不复用',timestamp()))

    def recovery_rules(self, company_id: int) -> list[RecoveryRule]:
        with self.connection() as con:
            return [RecoveryRule(row["code"], row["strategy"], row["max_retries"], bool(row["enabled"]))
                    for row in con.execute("SELECT * FROM recovery_rules WHERE company_id=? ORDER BY rowid", (company_id,))]

    def save_recovery_rules(self, company_id: int, rules: list[RecoveryRule]) -> None:
        for rule in rules:
            rule.validate()
        with self.connection() as con:
            for rule in rules:
                con.execute("UPDATE recovery_rules SET strategy=?,max_retries=?,enabled=? WHERE company_id=? AND code=?",
                            (rule.strategy, rule.max_retries, int(rule.enabled), company_id, rule.code))

    def enqueue(self, company_id: int, root: Path, invoices: list) -> int:
        added = 0
        with self.connection() as con:
            con.execute("BEGIN IMMEDIATE")
            for invoice in invoices:
                existing = con.execute("""SELECT id FROM tasks WHERE company_id=? AND scan_root=?
                    AND relative_path=? AND fingerprint=?""",
                                       (company_id, str(root.resolve()), str(invoice.relative_path), invoice.fingerprint)).fetchone()
                if existing:
                    continue
                # A moved project must not create a second task merely because
                # the stored scan root is the former, audited project path.
                from .relocation import relocated
                old_roots=con.execute("SELECT scan_root FROM tasks WHERE company_id=? AND relative_path=? AND fingerprint=?",
                                      (company_id,str(invoice.relative_path),invoice.fingerprint)).fetchall()
                if any(relocated(old[0]).resolve()==root.resolve() for old in old_roots):
                    continue
                duplicate = con.execute("SELECT id FROM tasks WHERE company_id=? AND fingerprint=? LIMIT 1",
                                        (company_id, invoice.fingerprint)).fetchone()
                status = TaskStatus.DUPLICATE if duplicate else TaskStatus.QUEUED
                task_id = uuid4().hex
                con.execute("""INSERT INTO tasks(id,company_id,scan_root,source,relative_path,fingerprint,
                    cost_center,status,error_code,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                            (task_id, company_id, str(root.resolve()), str(invoice.source), str(invoice.relative_path),
                             invoice.fingerprint, invoice.cost_center_candidate, status,
                             ErrorCode.DUPLICATE_INVOICE if duplicate else "", timestamp(), timestamp()))
                self._event(con, company_id, task_id, "WARNING" if duplicate else "INFO",
                            "同内容 PDF，暂停并人工复核" if duplicate else "扫描完成，进入模拟队列",
                            ErrorCode.DUPLICATE_INVOICE if duplicate else "")
                added += 1
        return added

    def tasks(self, company_id: int) -> list[dict]:
        with self.connection() as con:
            records=[dict(row) for row in con.execute("SELECT * FROM tasks WHERE company_id=? ORDER BY created_at,rowid", (company_id,))]
        from .relocation import relocated
        for record in records:
            original=record['source'];mapped=relocated(original,expected_sha=record['fingerprint'])
            if mapped!=Path(original):record['historical_source']=original;record['source']=str(mapped)
            original_root=record['scan_root'];mapped_root=relocated(original_root)
            if mapped_root!=Path(original_root):record['historical_scan_root']=original_root;record['scan_root']=str(mapped_root)
        return records

    def task(self, task_id: str) -> dict:
        with self.connection() as con:
            row = con.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                raise ValueError("任务不存在")
            return dict(row)

    def transition(self, task_id: str, status: str, message: str, error_code: str = "",
                   result: dict | None = None, increment_retry: bool = False) -> None:
        TaskStatus(status)
        with self.connection() as con:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if not row or status not in TRANSITIONS[row["status"]]:
                raise ValueError(f"不允许的任务状态转换：{row['status'] if row else '?'} → {status}")
            con.execute("UPDATE tasks SET status=?,error_code=?,result=?,retries=retries+?,updated_at=? WHERE id=?",
                        (status, error_code, json.dumps(result, ensure_ascii=False, default=str) if result is not None else row["result"],
                         int(increment_retry), timestamp(), task_id))
            self._event(con, row["company_id"], task_id, "ERROR" if error_code else "INFO", message,
                        error_code, {"from": row["status"], "to": status, "simulated": True})

    def recover_interrupted(self) -> int:
        with self.connection() as con:
            rows = con.execute("SELECT * FROM tasks WHERE status IN ('RUNNING','RECOVERING','ERROR')").fetchall()
            for row in rows:
                con.execute("UPDATE tasks SET status='PAUSED',updated_at=? WHERE id=?", (timestamp(), row["id"]))
                self._event(con, row["company_id"], row["id"], "WARNING", "检测到中断任务，已暂停；编号预约保留", "INTERRUPTED")
            return len(rows)

    @staticmethod
    def _event(con, company_id, task_id, level, message, code="", context=None) -> None:
        con.execute("INSERT INTO events(company_id,task_id,level,code,message,context,created_at) VALUES (?,?,?,?,?,?,?)",
                    (company_id, task_id, level, code, message,
                     json.dumps(context or {}, ensure_ascii=False), timestamp()))

    def log(self, company_id: int | None, message: str, level: str = "INFO", code: str = "", context=None) -> None:
        with self.connection() as con:
            self._event(con, company_id, None, level, message, code, context)

    def events(self, company_id: int, limit: int = 300) -> list[dict]:
        with self.connection() as con:
            return [dict(row) for row in con.execute("SELECT * FROM events WHERE company_id=? ORDER BY id DESC LIMIT ?",
                                                    (company_id, limit))]

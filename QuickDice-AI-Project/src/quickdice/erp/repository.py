"""Local ERP pilot state.  This is our SQLite only; QuickDice's database is never touched."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any
from uuid import uuid4

from ..storage import Store
from .models import ErpInvoicePayload, ErpJobStatus


SCHEMA = """
CREATE TABLE IF NOT EXISTS erp_jobs (
    id TEXT PRIMARY KEY,
    company_id INTEGER NOT NULL,
    document_sha TEXT NOT NULL,
    export_identity TEXT NOT NULL,
    invoice_key TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    resume_status TEXT NOT NULL DEFAULT '',
    voucher_no TEXT NOT NULL DEFAULT '',
    error_code TEXT NOT NULL DEFAULT '',
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(company_id, document_sha, export_identity)
);
CREATE UNIQUE INDEX IF NOT EXISTS erp_job_invoice_key
    ON erp_jobs(company_id, invoice_key) WHERE invoice_key != '';
CREATE TABLE IF NOT EXISTS erp_vouchers (
    company_id INTEGER NOT NULL,
    voucher_no TEXT NOT NULL,
    invoice_key TEXT NOT NULL,
    document_sha TEXT NOT NULL,
    status TEXT NOT NULL,
    verified_at TEXT NOT NULL,
    PRIMARY KEY(company_id, voucher_no)
);
CREATE TABLE IF NOT EXISTS erp_events (
    id INTEGER PRIMARY KEY,
    job_id TEXT NOT NULL,
    level TEXT NOT NULL,
    step TEXT NOT NULL,
    message TEXT NOT NULL,
    context TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS erp_artifacts (
    id INTEGER PRIMARY KEY,
    job_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    path TEXT NOT NULL,
    sha256 TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ErpRepository:
    def __init__(self, store: Store):
        self.store = store

    def ensure_schema(self) -> None:
        with self.store.connection() as db:
            db.executescript(SCHEMA)

    def create_job(self, payload: ErpInvoicePayload, status: ErpJobStatus = ErpJobStatus.DRAFT) -> dict:
        self.ensure_schema()
        existing = self.find_job(payload.company_id, payload.source_sha256, payload.export_identity)
        if existing:
            return existing
        job_id = uuid4().hex
        stamp = now()
        with self.store.connection() as db:
            try:
                db.execute(
                    "INSERT INTO erp_jobs(id,company_id,document_sha,export_identity,invoice_key,status,payload,created_at,updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (job_id, payload.company_id, payload.source_sha256, payload.export_identity,
                     payload.invoice_key(), str(status), payload.to_json(), stamp, stamp),
                )
            except sqlite3.IntegrityError:
                existing = db.execute(
                    "SELECT * FROM erp_jobs WHERE company_id=? AND invoice_key=? ORDER BY created_at DESC LIMIT 1",
                    (payload.company_id, payload.invoice_key()),
                ).fetchone()
                if existing:
                    return dict(existing)
                raise
            self._event(db, job_id, "INFO", "CREATE", "ERP job created", payload=payload.to_dict())
        return self.job(job_id)

    def job(self, job_id: str) -> dict:
        self.ensure_schema()
        with self.store.connection() as db:
            row = db.execute("SELECT * FROM erp_jobs WHERE id=?", (job_id,)).fetchone()
        if not row:
            raise KeyError(f"ERP job not found: {job_id}")
        return dict(row)

    def find_job(self, company_id: int, document_sha: str, export_identity: str) -> dict | None:
        self.ensure_schema()
        with self.store.connection() as db:
            row = db.execute(
                "SELECT * FROM erp_jobs WHERE company_id=? AND document_sha=? AND export_identity=?",
                (company_id, document_sha, export_identity),
            ).fetchone()
        return dict(row) if row else None

    def find_by_invoice_key(self, company_id: int, invoice_key: str) -> dict | None:
        self.ensure_schema()
        with self.store.connection() as db:
            row = db.execute(
                "SELECT * FROM erp_jobs WHERE company_id=? AND invoice_key=? ORDER BY created_at DESC LIMIT 1",
                (company_id, invoice_key),
            ).fetchone()
        return dict(row) if row else None

    def list_jobs(self, company_id: int, limit: int = 100) -> list[dict]:
        self.ensure_schema()
        with self.store.connection() as db:
            rows = db.execute(
                "SELECT * FROM erp_jobs WHERE company_id=? ORDER BY created_at DESC LIMIT ?",
                (company_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def update_status(self, job_id: str, status: ErpJobStatus, *, error_code: str = "", voucher_no: str = "") -> None:
        self.ensure_schema()
        with self.store.connection() as db:
            db.execute(
                "UPDATE erp_jobs SET status=?,error_code=?,voucher_no=COALESCE(NULLIF(?,''),voucher_no),updated_at=? WHERE id=?",
                (str(status), error_code, voucher_no, now(), job_id),
            )

    def pause(self, job_id: str, resume_status: ErpJobStatus, reason: str) -> None:
        self.ensure_schema()
        with self.store.connection() as db:
            db.execute(
                "UPDATE erp_jobs SET status=?,resume_status=?,updated_at=? WHERE id=?",
                (str(ErpJobStatus.PAUSED), str(resume_status), now(), job_id),
            )
        self.event(job_id, "WARNING", "PAUSE", reason)

    def event(self, job_id: str, level: str, step: str, message: str, **context: Any) -> None:
        self.ensure_schema()
        with self.store.connection() as db:
            self._event(db, job_id, level, step, message, **context)

    @staticmethod
    def _event(db, job_id: str, level: str, step: str, message: str, **context: Any) -> None:
        db.execute(
            "INSERT INTO erp_events(job_id,level,step,message,context,created_at) VALUES (?,?,?,?,?,?)",
            (job_id, level, step, message, json.dumps(context, ensure_ascii=False, default=str), now()),
        )

    def artifact(self, job_id: str, kind: str, path: str | Path, digest: str = "") -> None:
        self.ensure_schema()
        with self.store.connection() as db:
            db.execute(
                "INSERT INTO erp_artifacts(job_id,kind,path,sha256,created_at) VALUES (?,?,?,?,?)",
                (job_id, kind, str(path), digest, now()),
            )

    def record_voucher(self, company_id: int, voucher_no: str, invoice_key: str, document_sha: str,
                       status: str = "verified") -> None:
        self.ensure_schema()
        with self.store.connection() as db:
            db.execute(
                "INSERT OR IGNORE INTO erp_vouchers(company_id,voucher_no,invoice_key,document_sha,status,verified_at) "
                "VALUES (?,?,?,?,?,?)",
                (company_id, voucher_no, invoice_key, document_sha, status, now()),
            )

    def voucher_exists(self, company_id: int, invoice_key: str) -> bool:
        self.ensure_schema()
        with self.store.connection() as db:
            row = db.execute(
                "SELECT 1 FROM erp_vouchers WHERE company_id=? AND invoice_key=? LIMIT 1",
                (company_id, invoice_key),
            ).fetchone()
        return bool(row)

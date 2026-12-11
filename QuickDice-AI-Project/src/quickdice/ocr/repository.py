"""Separate SQLite audit store; existing Phase 1 schema and GSCode are untouched."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3


class ReviewRepository:
    def __init__(self, path):
        self.path=Path(path)
        self.path.parent.mkdir(parents=True,exist_ok=True)
        with self.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS corrections (
                    id INTEGER PRIMARY KEY, company TEXT NOT NULL, document_sha TEXT NOT NULL,
                    field TEXT NOT NULL, original_json TEXT NOT NULL, before_value TEXT,
                    after_value TEXT, reason TEXT NOT NULL, created TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS settings (
                    company TEXT PRIMARY KEY, settings_json TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS jobs (
                    company TEXT NOT NULL, document_sha TEXT NOT NULL, source TEXT NOT NULL,
                    status TEXT NOT NULL, result TEXT, updated TEXT NOT NULL,
                    PRIMARY KEY(company, document_sha));
            ''')
            columns={row[1] for row in db.execute('PRAGMA table_info(corrections)')}
            if 'revision' not in columns:
                db.execute("ALTER TABLE corrections ADD COLUMN revision TEXT NOT NULL DEFAULT ''")

    def connect(self):
        return sqlite3.connect(self.path,timeout=10)

    def settings(self,company):
        with self.connect() as db:
            row=db.execute('SELECT settings_json FROM settings WHERE company=?',(str(company),)).fetchone()
        return json.loads(row[0]) if row else {}

    def save_settings(self,company,settings):
        with self.connect() as db:
            db.execute('INSERT OR REPLACE INTO settings VALUES (?,?)',(str(company),json.dumps(settings,ensure_ascii=False)))

    def correct(self,company,sha,field,original,before,after,reason,revision=''):
        if not reason.strip(): raise ValueError('请填写修正依据')
        with self.connect() as db:
            db.execute('INSERT INTO corrections(company,document_sha,field,original_json,before_value,after_value,reason,created,revision) VALUES (?,?,?,?,?,?,?,?,?)',
                (str(company),sha,field,json.dumps(original,ensure_ascii=False),before,after,reason,datetime.now(timezone.utc).isoformat(),revision))

    def corrections(self,company,sha):
        with self.connect() as db:
            db.row_factory=sqlite3.Row
            return [dict(row) for row in db.execute('SELECT * FROM corrections WHERE company=? AND document_sha=? ORDER BY id',(str(company),sha))]

    def job(self,company,sha,source,status,result=None):
        with self.connect() as db:
            db.execute('INSERT OR REPLACE INTO jobs VALUES (?,?,?,?,?,?)',
                (str(company),sha,str(source),status,str(result) if result else None,datetime.now(timezone.utc).isoformat()))

    def recover_interrupted(self,company):
        """Only call after acquiring the company worker lock."""
        with self.connect() as db:
            return db.execute("UPDATE jobs SET status='interrupted', updated=? WHERE company=? AND status='running'",
                (datetime.now(timezone.utc).isoformat(),str(company))).rowcount


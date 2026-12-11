"""UI preferences only, separate from finance/configuration and recognition records."""
import json
import sqlite3
from pathlib import Path


class UiState:
    def __init__(self,path):
        self.path=Path(path)
        with self.db() as db:db.execute('CREATE TABLE IF NOT EXISTS ui_preferences (company TEXT,key TEXT,value TEXT,PRIMARY KEY(company,key))')
    def db(self):return sqlite3.connect(self.path)
    def get(self,key,company='',default=None):
        with self.db() as db:row=db.execute('SELECT value FROM ui_preferences WHERE company=? AND key=?',(str(company),key)).fetchone()
        return json.loads(row[0]) if row else default
    def put(self,key,value,company=''):
        with self.db() as db:db.execute('INSERT OR REPLACE INTO ui_preferences VALUES (?,?,?)',(str(company),key,json.dumps(value,ensure_ascii=False)))

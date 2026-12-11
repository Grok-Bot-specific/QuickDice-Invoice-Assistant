"""Use the installed project's services directly, without importing its GUI.

Read commands use the existing Store methods with read-only SQLite connections.
The mutating command uses the same Store and fast_batch.execute as the GUI.
"""
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
import json
import os
import sqlite3
import sys

PROJECT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(PROJECT / 'src'))
from quickdice.storage import Store


class Problem(Exception):
    def __init__(self, code, message, retryable=False, exit_code=1):
        self.code, self.message = code, message
        self.retryable, self.exit_code = retryable, exit_code
        super().__init__(message)


class ReadOnlyStore(Store):
    def __init__(self, path):
        self.path = Path(path).resolve(strict=True)

    @contextmanager
    def connection(self):
        con = sqlite3.connect(self.path.as_uri() + '?mode=ro', uri=True, timeout=5)
        con.row_factory = sqlite3.Row
        try:
            yield con
        finally:
            con.close()


def load_json(path):
    return json.loads(Path(path).read_text(encoding='utf8'))


class Backend:
    def __init__(self, root=None, company=None):
        self.root = Path(root or os.environ.get('QUICKDICE_PROJECT_ROOT') or PROJECT).resolve(strict=True)
        self.data = self.root / 'data'
        self.store = ReadOnlyStore(self.data / 'quickdice.sqlite3')
        self.requested_company = company

    def active_company(self):
        if self.requested_company is not None:
            company = self.requested_company
        else:
            path = (self.data / 'ui-state.sqlite3').resolve(strict=True)
            with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True) as db:
                row = db.execute("SELECT value FROM ui_preferences WHERE company='' AND key='last_company'").fetchone()
            if not row:
                raise Problem('NO_ACTIVE_COMPANY', '请先在应用选择公司，或使用 --company。')
            company = json.loads(row[0])
        for item in self.store.companies():
            if str(item['id']) == str(company):
                return item
        raise Problem('COMPANY_NOT_FOUND', '所选公司不存在。')

    def companies(self):
        try:
            active = self.active_company()['id']
        except (Problem, FileNotFoundError):
            active = None
        return [dict(id=str(r['id']), name=r['name'], active=r['id'] == active)
                for r in self.store.companies()]

    def context(self):
        company = self.active_company()
        return company, self.store.config(company['id'])

    def model(self, company):
        from quickdice.fast_batch import choose_model
        try:
            return choose_model(self.data, company)
        except (ValueError, sqlite3.Error, FileNotFoundError):
            raise Problem('MODEL_NOT_READY', '请在配置 Agent 验证并应用 Gemini 视觉模型。') from None

    def scan(self, config):
        from quickdice.batch_manifest import scan
        if not config.invoice_root:
            raise Problem('INVOICE_ROOT_MISSING', '当前公司未设置发票根目录。')
        return scan(config.invoice_root)

    def company_output(self, company, config):
        if not config.output_root:
            raise Problem('OUTPUT_ROOT_MISSING', '当前公司未设置分析结果目录。')
        return Path(config.output_root) / ('company-' + sha256(str(company).encode()).hexdigest()[:16])

    def latest(self, company, config):
        path = self.company_output(company, config) / 'fast-seven/latest.json'
        if not path.exists():
            return None
        index = load_json(path)
        if str(index.get('company')) != str(company) or index.get('simulated'):
            raise Problem('RESULT_SCOPE_MISMATCH', '已有结果与当前公司或发票目录不一致；未混用结果。')
        if Path(index.get('root', '')).resolve() != Path(config.invoice_root).resolve():
            return None  # A newly configured folder has no current results yet.
        return index

    def journals(self, company, config):
        base = self.company_output(company, config) / 'phase2ba3-ai'
        result = []
        for path in base.glob('*/batch.json'):
            journal = load_json(path)
            if str(journal.get('company')) == str(company) and not journal.get('simulated'):
                result.append(journal)
        return result

    def process(self, manifest, company, config, cancelled):
        from quickdice.fast_batch import execute
        selected = self.model(company)
        before = self.attempts(company, config)
        # Explicit invocation of process --all authorizes this scanned scope.
        # Existing core re-scans and validates scope, locks the company, reads the
        # Windows vault only on a cache miss, and performs all original rules.
        result = execute(store=Store(self.store.path), company=company, config=config,
                         manifest=manifest, selected=selected, authorized=True,
                         actor='用户/获授权 Agent 明确调用 quickdice invoice process --all',
                         cancelled=cancelled)
        return result, max(0, self.attempts(company, config) - before)

    def attempts(self, company, config):
        return sum(r.get('attempts', 0) for j in self.journals(company, config)
                   for r in j.get('files', {}).values())

    def live_status(self, company, config):
        # Inspect only while the shared core lock exists. No second state file,
        # timer or GUI process is created. A stale lock is not auto-removed here.
        if not (Path(config.output_root) / f'phase2a4-company-{company}.lock').exists():
            return {}
        from quickdice.fast_prompt import PROMPT
        selected = self.model(company)
        prompt_hash = sha256(PROMPT.encode('utf8')).hexdigest()
        result = {}
        for journal in self.journals(company, config):
            if (journal.get('model') != selected['model'] or journal.get('prompt_sha256') != prompt_hash
                    or journal.get('rule_fingerprint') != 'seven-fields-a4-v1'
                    or Path(journal.get('root', '')).resolve() != Path(config.invoice_root).resolve()):
                continue
            for row in journal.get('files', {}).values():
                if row.get('status') in ('pending', 'in_flight'):
                    result[(row['relative_path'], row.get('sha256'))] = 'processing' if row['status'] == 'in_flight' else 'pending'
        return result

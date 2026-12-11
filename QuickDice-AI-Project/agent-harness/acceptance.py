"""Authorized real-five-PDF CLI experiment. No GUI, secrets or raw model access.

Fails rather than extending authorization if the Phase 2B-A4 source set changed.
JSON is the only interface used to discover, operate and summarize the batch.
Direct filesystem checks below only verify resulting artifacts and audit deltas.
"""
from pathlib import Path
from hashlib import sha256
import json
import os
import shutil
import sqlite3
import subprocess
import time
from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parent.parent
REPORTS = ROOT / 'agent-harness/reports'


def digest(path):
    return sha256(Path(path).read_bytes()).hexdigest()


def book_content(path):
    book = load_workbook(path, read_only=True, data_only=False)
    try:
        sheet = book.active
        cells = [[dict(value=c.value, type=c.data_type, format=c.number_format) for c in row] for row in sheet]
        assert sheet.max_column == 17
        for number, row in enumerate(cells[1:], 1):
            assert row[0]['value'] == number and row[3]['value'] == 1
            assert all(row[c-1]['value'] is None for c in (6,7,8,9,11,12,13,14,15,16))
        return cells
    finally:
        book.close()


def ledger():
    path = ROOT / 'data/quickdice.sqlite3'
    result = {}
    with sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True) as db:
        names = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        for name in ('companies','stock_rules','code_allocations','export_code_reservations',
                     'export_sequence_offsets','export_printed_codes','events','tasks'):
            if name in names:
                rows = db.execute('SELECT * FROM "'+name+'"').fetchall()
                stable = sorted(json.dumps(row,ensure_ascii=False,sort_keys=True) for row in rows)
                result[name] = dict(rows=len(rows),sha256=sha256(json.dumps(stable).encode()).hexdigest())
    return result


def main():
    cli = shutil.which('quickdice')
    if not cli:
        raise RuntimeError('Installed quickdice must be on PATH')
    observations = []
    def command(args, label):
        start = time.perf_counter()
        proc = subprocess.run([cli,'--json',*args],capture_output=True,text=True,encoding='utf8',timeout=900)
        elapsed = time.perf_counter()-start
        if proc.stderr:
            raise AssertionError('CLI unexpectedly emitted stderr')
        value = json.loads(proc.stdout)
        (REPORTS/(label+'.json')).write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf8')
        observations.append(dict(command=args,exit_code=proc.returncode,wall_seconds=elapsed,label=label))
        print(json.dumps(dict(label=label,exit_code=proc.returncode,wall_seconds=round(elapsed,3)),ensure_ascii=False),flush=True)
        assert proc.returncode == 0 and value['success'], label
        return value['data']

    baseline = json.loads((ROOT/'docs/phase2ba4/RESULT-INDEX.json').read_text(encoding='utf8'))
    before = {r['source']:dict(sha256=r['sha256'],path=r['excel']['output'],
                              excel_sha=digest(r['excel']['output']),cells=book_content(r['excel']['output']))
              for r in baseline['files']}
    before_ledger = ledger()
    started = time.perf_counter()
    help_run = subprocess.run([cli,'--help'],capture_output=True,text=True,encoding='utf8',timeout=120)
    startup = time.perf_counter()-started
    assert help_run.returncode == 0
    status = command(['status'],'01-status')
    command(['company','list'],'02-companies')
    scan = command(['invoice','scan'],'03-scan')
    assert {(r['pdf'],r['sha256']) for r in scan['files']} == {(p,r['sha256']) for p,r in before.items()}, 'Source scope changed'
    output = command(['results','path'],'04-results-path')
    output_root = Path(output['path'])
    original_xlsx = {str(p):digest(p) for p in output_root.rglob('*.xlsx')}
    # Necessary original AI evidence only; do not print or copy raw responses.
    ai_root = output_root.parent/'phase2ba3-ai'
    evidence_before = {str(p):digest(p) for p in ai_root.glob('*/*')
                       if p.name.endswith(('.response.json.gz','.extraction.json'))}
    processed = command(['invoice','process','--all'],'05-process')
    current = command(['invoice','status'],'06-invoice-status')
    errors = command(['errors','list'],'07-errors')
    repeated = command(['invoice','process','--all'],'08-repeat-process')
    final = command(['invoice','status'],'09-final-status')
    checks = []
    for row in final['files']:
        old = before[row['pdf']]
        checks.append(dict(pdf=row['pdf'],rows=row['item_rows'],
            same_source=digest(row['pdf'])==old['sha256'],
            same_path=row['excel_path']==old['path'],
            same_xlsx_hash=digest(row['excel_path'])==old['excel_sha'],
            same_cells_and_formats=book_content(row['excel_path'])==old['cells'],
            reused=row['excel_reused'],status=row['status']))
    after_xlsx = {str(p):digest(p) for p in output_root.rglob('*.xlsx')}
    evidence_after = {str(p):digest(p) for p in ai_root.glob('*/*')
                      if p.name.endswith(('.response.json.gz','.extraction.json'))}
    integrity = dict(all_files_equivalent=all(all(r[k] for k in ('same_source','same_path','same_xlsx_hash','same_cells_and_formats','reused')) for r in checks),
        business_ledgers_unchanged=ledger()==before_ledger,
        excel_inventory_unchanged=original_xlsx==after_xlsx,
        original_ai_evidence_unchanged=evidence_before==evidence_after,
        new_api_attempts=processed['api_attempts']+repeated['api_attempts'])
    assert integrity['all_files_equivalent'] and integrity['business_ledgers_unchanged']
    assert integrity['excel_inventory_unchanged'] and integrity['original_ai_evidence_unchanged']
    assert integrity['new_api_attempts']==0
    assert processed['excel_generated']==scan['pdf_count']==repeated['excel_generated']
    result = dict(input_type='real PDFs, existing legitimate A4 AI/OCR cache',simulated=False,
        gui_used=False,screenshots_used=False,mouse_used=False,cli=str(cli),
        help_startup_seconds=startup,observations=observations,integrity=integrity,files=checks,
        json_only_answer=dict(found=scan['pdf_count'],pages=scan['page_count'],processed=processed['processed'],
            excel_generated=processed['excel_generated'],item_rows=processed['item_rows'],
            warnings=[dict(pdf=r['pdf'],warnings=r['warnings']) for r in final['files'] if r['warning_count']],
            failed=[r['pdf'] for r in final['files'] if r['failed']],output_directory=output['path'],
            financial_reviewed=False),ledger_before=before_ledger,ledger_after=ledger())
    (REPORTS/'REAL-ACCEPTANCE.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
    print(json.dumps(dict(acceptance='passed',**integrity),ensure_ascii=False),flush=True)


if __name__=='__main__': main()

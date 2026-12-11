"""Compact status views over core manifests and results. No extraction/export logic."""
from pathlib import Path
from hashlib import sha256
from ..utils.quickdice_backend import Problem

GENERATED = {'generated', 'generated_with_warnings'}
STATES = GENERATED | {'pending', 'processing', 'needs_attention', 'failed'}


def project_rows(manifest, index):
    old = {(r['relative_path'], r.get('sha256')): r for r in (index or {}).get('files', [])}
    result = []
    for source in manifest['files']:
        matched = old.get((source['relative_path'], source.get('sha256')), {})
        record = matched if source.get('status') != 'failed' else source
        excel = record.get('excel') or {}
        state = record.get('status', 'pending')
        state = state if state in STATES else 'needs_attention'
        warnings = list(excel.get('warnings') or [])
        # Only user-actionable messages, not candidate evidence or technical JSON.
        for key in ('recheck_warning', 'ocr_warning', 'group_warning'):
            if record.get(key):
                warnings.append(record[key])
        error = record.get('error')
        if state in GENERATED:
            path = Path(excel.get('output') or '')
            if not path.is_file() or sha256(path.read_bytes()).hexdigest() != excel.get('output_sha256'):
                state, error = 'needs_attention', '结果文件缺失或已改变，请检查；未覆盖已有文件。'
        result.append(dict(pdf=source['source'], relative_path=source['relative_path'],
                           sha256=source.get('sha256'), pages=source.get('pages'), status=state,
                           item_rows=excel.get('rows', 0), excel_path=excel.get('output'),
                           warnings=warnings, warning_count=len(warnings), failed=state == 'failed',
                           error=error, excel_reused=bool(excel.get('reused')),
                           ai_reused=bool(record.get('ai_reused')),
                           financial_reviewed=False))
    return result


def summarize(rows):
    return dict(found=len(rows), processed=sum(r['status'] not in ('pending', 'processing') for r in rows),
                excel_generated=sum(r['status'] in GENERATED for r in rows),
                with_warnings=sum(r['status'] in GENERATED and r['warning_count'] > 0 for r in rows),
                failed=sum(r['status'] == 'failed' for r in rows),
                needs_attention=sum(r['status'] == 'needs_attention' for r in rows),
                pending=sum(r['status'] == 'pending' for r in rows),
                processing=sum(r['status'] == 'processing' for r in rows),
                item_rows=sum(r['item_rows'] for r in rows), financial_reviewed=False)


def inspect(backend):
    company, config = backend.context()
    manifest = backend.scan(config)
    index = backend.latest(company['id'], config)
    rows = project_rows(manifest, index)
    live = backend.live_status(company['id'], config)
    for row in rows:
        status = live.get((row['relative_path'], row['sha256']))
        if status:
            row['status'] = status
            row['failed'] = status == 'failed'
    return company, config, manifest, index, rows


def dispatch(backend, command, cancelled=lambda: False):
    if command == 'company list':
        return dict(companies=backend.companies())
    if command == 'results path':
        company, config = backend.context()
        path = backend.company_output(company['id'], config) / 'QUICKDICE-EXPORT'
        return dict(path=str(path), exists=path.is_dir())
    company, config, manifest, index, rows = inspect(backend)
    if command == 'invoice process':
        if not manifest['complete']:
            raise Problem('SCAN_INCOMPLETE', '存在无法扫描的目录，未启动云端处理。', True)
        index, attempts = backend.process(manifest, company['id'], config, cancelled)
        rows = project_rows(manifest, index)
        return dict(**summarize(rows), files=rows, api_attempts=attempts,
                    cost='unknown' if attempts else 'no_new_requests',
                    output_directory=str(backend.company_output(company['id'], config) / 'QUICKDICE-EXPORT'),
                    cancelled=cancelled(), erp_write=False)
    if command == 'status':
        try:
            model = backend.model(company['id'])['model']
        except Problem:
            model = None
        return dict(company=dict(id=str(company['id']), name=company['name']),
                    invoice_root=config.invoice_root, output_root=config.output_root,
                    default_model=model, pending_pdfs=sum(r['status'] not in GENERATED for r in rows),
                    recent_batch=summarize(rows) if index else None, pdf_count=manifest['pdf_count'],
                    page_count=manifest['page_count'], scan_complete=manifest['complete'], erp_write=False)
    if command == 'invoice scan':
        return dict(pdf_count=manifest['pdf_count'], page_count=manifest['page_count'], bytes=manifest['bytes'],
                    new_files=sum(r['status'] == 'pending' for r in rows),
                    processed_files=sum(r['status'] in GENERATED for r in rows),
                    file_errors=sum(bool(r.get('error')) for r in manifest['files']),
                    directory_errors=len(manifest['directory_errors']), complete=manifest['complete'],
                    files=rows, cloud_called=False)
    if command == 'invoice status':
        return dict(**summarize(rows), files=rows)
    if command == 'errors list':
        issues = []
        for row in rows:
            if row['error']:
                issues.append(dict(pdf=row['pdf'], severity='error', message=row['error'], status=row['status']))
            issues.extend(dict(pdf=row['pdf'], severity='warning', message=w, status=row['status']) for w in row['warnings'])
        issues.extend(dict(pdf=None, severity='error', message='目录无法读取', path=r['path'])
                      for r in manifest['directory_errors'])
        return dict(issues=issues, count=len(issues))
    raise Problem('UNKNOWN_COMMAND', '命令不存在。', exit_code=2)

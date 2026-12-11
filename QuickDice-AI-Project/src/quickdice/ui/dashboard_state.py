"""Read-only aggregation. Dry Run completion is never financial completion."""
import hashlib,sqlite3,json
from pathlib import Path


def snapshot(window):
    company=window.company_id
    if company is None:return dict(rows=[],total=0,pending=0,running=0,review=0,done=0)
    tasks=window.store.tasks(company);rows={}
    def demo(source):return Path(source).resolve().is_relative_to(window.demo_base.resolve())
    for task in tasks:
        if task['status']=='SIMULATED' or demo(task['source']):continue
        rows[task['source']]=dict(source=task['source'],status='running' if task['status'] in ('RUNNING','RECOVERING') else 'review' if task['status'] in ('PAUSED','ERROR','DUPLICATE') else 'pending')
    paths=[]
    root=window.path_inputs['output_root'].text()
    if root:paths.append(Path(root)/('company-'+hashlib.sha256(str(company).encode()).hexdigest()[:16])/'recognition/review.sqlite3')
    if window.invoice_review.repository:paths.append(window.invoice_review.repository.path)
    for path in set(paths):
        if not path.is_file():continue
        try:
            with sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=.2) as db:
                for source,status,result in db.execute('SELECT source,status,result FROM jobs WHERE company=?',(str(company),)):
                    if demo(source):continue
                    state='running' if status=='running' else 'done' if status=='reviewed' else 'review'
                    rows[source]=dict(source=source,status=state,result=result)
        except sqlite3.Error:continue
    if window.invoice_review.document and not window.invoice_review.document.get('simulated'):
        source=window.invoice_review.document['source_pdf']
        rows.setdefault(source,dict(source=source,status='review',result=str(window.invoice_review.result_path)))
    batch=None
    try:
        from ..scanner import PROJECT_ROOT
        from ..relocation import relocated
        config=window.store.config(company);base=Path(config.output_root)/('company-'+hashlib.sha256(str(company).encode()).hexdigest()[:16])/'phase2a4-batches'
        journals=sorted(base.glob('*/batch.json'),key=lambda p:p.stat().st_mtime_ns,reverse=True) if config.output_root else []
        if journals:
            state=json.loads(journals[0].read_text(encoding='utf-8'))
            if not state.get('simulated') and str(state['company'])==str(company) and relocated(state['root']).resolve()==Path(config.invoice_root).resolve():
                index_path=PROJECT_ROOT/'docs/phase2a4/INDEX.json';index=json.loads(index_path.read_text(encoding='utf-8')) if index_path.is_file() else {}
                matches=str(index.get('company'))==str(company) and relocated(index.get('root','')).resolve()==relocated(state['root']).resolve()
                local={(r['relative_path'],r['sha256']):str(relocated(r.get('local',{}).get('rapid_en',{}).get('path'))) for r in index.get('files',[]) if matches and r.get('local',{}).get('rapid_en',{}).get('path')}
                batch_rows=[];finished=failed=0
                for item in state['files']:
                    statuses=[v['status'] for v in item['providers'].values()]
                    if any(s=='running' for s in statuses):status='running'
                    elif any(s=='pending' for s in statuses):status='pending'
                    elif any(s in ('failed','indeterminate','unsupported','paused') for s in statuses):status='failed';finished+=1;failed+=1
                    else:status='review';finished+=1
                    source=relocated(item['source'],expected_sha=item['sha256'])
                    batch_rows.append(dict(source=str(source),status=status,result=local.get((item['relative_path'],item['sha256']))))
                rows={r['source']:r for r in batch_rows}
                batch=dict(total=len(batch_rows),processed=finished,failed=failed,review=sum(r['status']=='review' for r in batch_rows),journal=str(journals[0]))
    except (OSError,ValueError,KeyError,TypeError,AttributeError):pass
    result=dict(rows=list(rows.values()),total=len(rows))
    result.update({state:sum(row['status']==state for row in rows.values()) for state in ('pending','running','review','done')})
    result['batch']=batch
    return result

"""Conservative, manifest-first cleanup of proven generated files; no directory deletion."""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil

ROOT=Path(__file__).resolve().parents[1]
PROTECTED=('Screenshots','Sample-Invoices','Reference-Data','Excel-Template','Requirements',
           '.venv','models','data','docs/phase2a')
DEST=ROOT/'docs/cleanup/phase2a1'
PROTECTED_ROOTS=tuple((ROOT/p).resolve() for p in PROTECTED)


def protected(path):
    resolved=path.resolve()
    if not resolved.is_relative_to(ROOT.resolve()) or path.is_symlink():return True
    if any(resolved.is_relative_to(p) for p in PROTECTED_ROOTS):return True
    lowered=path.name.lower()
    if any(x in lowered for x in ('.sqlite','.db','.wal','.shm')):return True
    try:
        with path.open('rb') as stream:
            if stream.read(16)==b'SQLite format 3\x00':return True
    except OSError:return True
    return False


def inventory():
    files=[]
    for folder,dirs,names in os.walk(ROOT,followlinks=False):
        dirs[:]=[d for d in dirs if not (Path(folder)/d).is_symlink() and not (Path(folder)/d).is_junction()]
        for name in names:
            path=Path(folder)/name
            if path.is_file() and not path.is_symlink():
                try:files.append((path,path.stat().st_size))
                except OSError:pass
    return files


def plan():
    files=inventory()
    print(f'Inventory: {len(files)} files, {sum(s for _,s in files)} bytes',flush=True)
    references=[]
    for path,size in files:
        relative=path.relative_to(ROOT).as_posix()
        if relative.startswith(('.venv/','models/','.work-tmp/','.pytest_cache/','docs/cleanup/')):continue
        if path.suffix.lower() not in ('.md','.py','.json','.toml','.yaml','.yml','.ps1','.cmd','.txt'):continue
        if size>12_000_000:continue
        try:references.append((relative,path.read_text('utf-8',errors='ignore').replace('\\\\','/').replace('\\','/')))
        except OSError:pass
    print(f'Reference texts: {len(references)}',flush=True)
    candidates=[];retained=[]
    for path,size in files:
        relative=path.relative_to(ROOT).as_posix()
        reason=None
        parts=Path(relative).parts
        if relative.startswith('.work-tmp/') and len(parts)>1:
            if parts[1].startswith('pip-'):reason='过期 pip 下载/解包/元数据工作副本；运行依赖已在 .venv，非运行文件'
            elif parts[1].startswith('pytest-') and 'recognition' not in parts and 'annotations' not in parts:
                reason='上一阶段 pytest 隔离临时夹具输出，可由有效测试重新生成；保留数据库和识别缓存'
        if '__pycache__' in parts and path.suffix=='.pyc':reason='Python 可再生字节码缓存'
        if relative.startswith('.pytest_cache/'):reason='pytest 可再生运行缓存'
        if relative.startswith(('docs/qa/','docs/phase1.5/')) and path.suffix.lower() in ('.png','.jpg','.jpeg'):
            refs=[p for p,t in references if p!=relative and (relative in t or path.name in t)]
            # before/ and *-continued.png are also referenced through report directories
            # and generator patterns. Preserve them even without a literal filename.
            duplicate=ROOT/'docs/phase1.5/before'/path.name
            if not refs and relative.startswith('docs/qa/gui-') and duplicate.is_file() and sha256(duplicate.read_bytes()).digest()==sha256(path.read_bytes()).digest():
                reason='Phase 1 GUI 重复副本，与保留的 docs/phase1.5/before 同名文件哈希一致；历史报告已改指保留副本'
            else:retained.append(dict(path=relative,bytes=size,references=refs))
        if not reason:continue
        if protected(path):continue
        refs=[p for p,t in references if p!=relative and (relative in t or (len(path.name)>18 and path.name in t))]
        if refs:
            retained.append(dict(path=relative,bytes=size,references=refs));continue
        if path.suffix=='.json':
            try:
                text=path.read_text('utf-8')
                if '"confirmed": true' in text or '"source": "manual"' in text:
                    retained.append(dict(path=relative,bytes=size,references=['确认/人工来源标记，保守保留']));continue
            except OSError:continue
        candidates.append(dict(path=relative,bytes=size,reason=reason,sha256=sha256(path.read_bytes()).hexdigest(),references=[]))
    result=dict(created=datetime.now(timezone.utc).isoformat(),root=str(ROOT),project_bytes_before=sum(s for _,s in files),
        disk_free_before=shutil.disk_usage(ROOT).free,candidate_bytes=sum(x['bytes'] for x in candidates),
        candidates=candidates,retained_referenced_generated=retained,
        policy='Only individually listed, unreferenced generated files. Preserve every SQLite and all current OCR evidence. No recursive directory deletion.')
    DEST.mkdir(parents=True,exist_ok=True)
    (DEST/'manifest.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in result.items() if k not in ('candidates','retained_referenced_generated')},ensure_ascii=False))


def apply():
    manifest=json.loads((DEST/'manifest.json').read_text('utf-8'))
    deleted=[];skipped=[]
    for entry in manifest['candidates']:
        path=ROOT/entry['path']
        if protected(path) or not path.is_file() or sha256(path.read_bytes()).hexdigest()!=entry['sha256']:
            skipped.append(entry['path']);continue
        path.unlink()  # Single verified literal path, no recursive deletion.
        deleted.append(entry)
    after=inventory()
    report=dict(project_bytes_before=manifest['project_bytes_before'],project_bytes_after=sum(s for _,s in after),
        deleted_bytes=sum(x['bytes'] for x in deleted),deleted_files=len(deleted),
        disk_free_before=manifest['disk_free_before'],disk_free_after=shutil.disk_usage(ROOT).free,
        skipped=skipped,deleted=deleted,
        note='Project totals are logical file bytes; new cleanup manifests affect totals. Free disk also changes with other applications.')
    (DEST/'result.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in report.items() if k!='deleted'},ensure_ascii=False))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--apply',action='store_true')
    if parser.parse_args().apply:apply()
    else:plan()

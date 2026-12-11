"""Read-only candidate quality. Words alone never decide whether a real SKU is valid."""
from pathlib import Path
import hashlib,json,re
from functools import lru_cache

def _text(value):return re.sub(r'\s+',' ',str(value or '')).strip().casefold()

@lru_cache(maxsize=16)
def _fixture(path,sha,mtime,manifest_path,manifest_mtime):
    pdf=Path(path);manifest=json.loads(Path(manifest_path).read_text(encoding='utf-8'))
    if manifest.get('synthetic') is not True or manifest.get('financial_document') is not False:return None
    if manifest.get('files',{}).get(pdf.name)!=sha or hashlib.sha256(pdf.read_bytes()).hexdigest()!=sha:return None
    return manifest

def fixture_assessment(document,item,fixtures_root=None):
    """Only an app-owned, hash-verified generated fixture may assert placeholder metadata."""
    from .scanner import PROJECT_ROOT
    try:
        root=(Path(fixtures_root) if fixtures_root else PROJECT_ROOT/'docs/phase2a3/test-data').resolve()
        from .relocation import relocated
        pdf=relocated(document['source_pdf'],expected_sha=document['sha256']).resolve();manifest_path=root/'SYNTHETIC-ground-truth.json'
        if pdf.parent!=root:return {}
        manifest=_fixture(str(pdf),document['sha256'],pdf.stat().st_mtime_ns,str(manifest_path),manifest_path.stat().st_mtime_ns)
        if not manifest:return {}
        serial=(item.get('serial_no') or {}).get('value');description=_text((item.get('description') or {}).get('value'))
        matches=[str(i+1) for i,line in enumerate(manifest.get('expected',{}).get('items',[])) if (serial is not None and str(serial)==str(line.get('serial_no'))) or (description and description==_text(line.get('description')))]
        matches=list(dict.fromkeys(matches))
        if len(matches)==1 and manifest.get('code_cases',{}).get(matches[0]) in ('unreadable','placeholder','blurred'):
            return dict(kind='test_placeholder',reason='经过哈希核对的合成资料将该单元格标记为不可读',source='verified_synthetic_fixture_manifest',original_preserved=True)
    except (KeyError,OSError,ValueError,TypeError):pass
    return {}

def assessment(row):
    field=row.get('code_context') or {};declared=row.get('code_assessment') or {}
    if declared.get('kind')=='test_placeholder' and declared.get('source')=='verified_synthetic_fixture_manifest':return declared
    if field.get('status') in ('unreadable','low_confidence','source_missing'):
        return dict(kind='unclear',reason='候选的识别 / 证据状态不可靠')
    confidences=[t.get('confidence') for t in field.get('evidence',[]) if isinstance(t,dict)]
    if any(type(v) in (int,float) and 0<=v<.5 for v in confidences):return dict(kind='unclear',reason='来源 OCR 的置信信息过低')
    return dict(kind='candidate',reason='保留票面候选，尚需人工核对')

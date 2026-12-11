"""Metadata and generated synthetic probes only. No financial document argument."""
import argparse,json
from pathlib import Path
from PySide6.QtCore import QLockFile
from .model_catalog import CatalogStore,run_experiment,safe_error
from .credentials import WindowsVault


def main():
    p=argparse.ArgumentParser()
    for name in ('database','data-dir','company','profile','mode','actor','cancel'):p.add_argument('--'+name,required=True)
    p.add_argument('--model',default='');p.add_argument('--max-requests',type=int,default=4);p.add_argument('--budget',default='1.00');p.add_argument('--rates',default='null');p.add_argument('--approved',action='store_true')
    p.add_argument('--output-limit',type=int,default=512)
    p.add_argument('--budget-group',default=None)
    a=p.parse_args();store=CatalogStore(a.database)
    lock=QLockFile(str(Path(a.database).with_suffix('.probe.lock')));lock.setStaleLockTime(0)
    if not lock.tryLock(0):print(json.dumps({'ok':False,'error':'另一个平台实验正在运行'}),flush=True);return 2
    try:
        result=run_experiment(store,WindowsVault(Path(a.data_dir).resolve()),a.company,a.profile,a.mode,a.model,a.actor,a.approved,
            a.max_requests,a.budget,json.loads(a.rates),cancelled=lambda:Path(a.cancel).exists(),output_limit=a.output_limit,budget_group=a.budget_group,
            progress=lambda stage,state:print(json.dumps(dict(event='probe_progress',stage=stage,state=state)),flush=True))
        print(json.dumps({'ok':True,'result':result},ensure_ascii=False),flush=True);return 0
    except Exception as exc:
        error=str(exc) if a.mode=='quick' and str(exc) in ('missing_key','model_not_accessible','cancelled','http_401','http_403','http_404','http_429') else safe_error(exc)
        print(json.dumps({'ok':False,'error':error},ensure_ascii=False),flush=True);return 1


if __name__=='__main__':raise SystemExit(main())

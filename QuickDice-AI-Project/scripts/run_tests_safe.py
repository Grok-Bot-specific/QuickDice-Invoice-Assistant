"""Use a brand-new test directory; never let pytest clear an existing SQLite workspace."""
import os
from pathlib import Path
import subprocess
import sys
import uuid
ROOT=Path(__file__).resolve().parents[1]
destination=ROOT/'.work-tmp'/('regression-'+uuid.uuid4().hex)
if destination.exists():raise RuntimeError('Refusing to reuse a test directory')
environment=dict(os.environ,PYTHONUTF8='1',TEMP=str(ROOT/'.work-tmp'),TMP=str(ROOT/'.work-tmp'))
args=sys.argv[1:]
report=ROOT/'docs/phase2b-a4-closure/TEST-RESULTS.xml'
if '--report' in args:
    index=args.index('--report')
    report=Path(args[index+1])
    if not report.is_absolute():report=ROOT/report
    del args[index:index+2]
report.parent.mkdir(parents=True,exist_ok=True)
raise SystemExit(subprocess.run([sys.executable,'-m','pytest','--basetemp',str(destination),'-q','-o','faulthandler_timeout=45','--junitxml',str(report),*args],cwd=ROOT,env=environment).returncode)

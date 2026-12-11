"""Sequential native Windows render matrix using process-level Qt DPI factors."""
import json
import os
from pathlib import Path
import subprocess
import sys

root=Path(__file__).resolve().parents[1]
probe="from PySide6.QtWidgets import QApplication; a=QApplication([]); print(a.primaryScreen().devicePixelRatio())"
environment=os.environ.copy()
environment.pop("QT_SCALE_FACTOR",None)
environment.pop("QT_QPA_PLATFORM",None)
native=float(subprocess.check_output([sys.executable,"-c",probe],env=environment,text=True).strip())
reports=[]
for width,height in [(1920,1080),(1366,768)]:
    for desired in [1.25,1.5]:
        label=f"{width}x{height}-{round(desired*100)}"
        env=environment.copy()
        env["QT_SCALE_FACTOR"]=str(desired/native)
        env["PYTHONUTF8"]="1"
        result=subprocess.run([sys.executable,str(root/"scripts/ui_qa.py"),"--width",str(width),"--height",str(height),
                               "--label",label,"--pages","0,1,2,3,4,5,6"],cwd=root,env=env,capture_output=True,text=True,encoding="utf-8",timeout=80)
        print(f"{label}: exit={result.returncode}",flush=True)
        path=root/"docs/phase1.5"/label/"layout-report.json"
        report=json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"error":result.stderr[-2000:]}
        report.update(label=label,exit_code=result.returncode,native_system_dpr=native,process_scale_factor=desired/native)
        reports.append(report)
        if result.returncode:
            print(result.stdout[-4000:]+result.stderr[-2000:],flush=True)
destination=root/"docs/phase1.5/dpi-matrix.json"
destination.write_text(json.dumps(reports,ensure_ascii=False,indent=2),encoding="utf-8")
raise SystemExit(1 if any(r["exit_code"] for r in reports) else 0)

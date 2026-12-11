"""Separate process; credentials come only from Windows vault, never CLI/stdout."""
import argparse,json
from pathlib import Path
from PySide6.QtCore import QLockFile
from .credentials import WindowsVault
from .ledger import VisionLedger
from .service import VisionService


def main():
    parser=argparse.ArgumentParser()
    for name in ('document','ledger','workspace','output','company','batch','grant','cancel'):parser.add_argument('--'+name,required=True)
    parser.add_argument('--scope',default='null')
    args=parser.parse_args();ledger=VisionLedger(args.ledger)
    lock=QLockFile(str(Path(args.ledger).with_name('vision-'+__import__('hashlib').sha256(args.company.encode()).hexdigest()[:16]+'.lock')))
    lock.setStaleLockTime(0)
    def emit(event):print(json.dumps(event,ensure_ascii=False),flush=True)
    if not lock.tryLock(0):emit({'event':'error','message':'该公司已有视觉实验运行'});return 2
    ledger.recover(args.company)
    try:
        document=json.loads(Path(args.document).read_text('utf-8'))
        service=VisionService(ledger,WindowsVault(Path(args.workspace).resolve()),args.output,cancelled=lambda:Path(args.cancel).exists())
        path,cached=service.run(document,args.company,args.batch,args.grant,scope=json.loads(args.scope))
        emit(dict(event='vision_result',path=str(path),cached=cached))
    except InterruptedError:emit(dict(event='error',message='已取消；已发出的请求可能产生费用，请查看调用台账'));return 1
    except Exception:
        # Do not serialize exceptions, response bodies, headers or credentials.
        if ledger.settings(args.company).failure_policy=='local_only':emit(dict(event='vision_fallback',message='云端实验未完成，已保留本地 OCR；没有重试或转发其他服务。'))
        else:emit(dict(event='error',message='视觉实验未完成。请检查授权、凭据、预算与调用台账；不会自动重试或切换服务。'))
        return 1
    return 0


if __name__=='__main__':raise SystemExit(main())

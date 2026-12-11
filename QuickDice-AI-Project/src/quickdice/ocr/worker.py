"""Isolated local OCR process JSONL protocol. This worker never uses the network."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sys
from .pipeline import RecognitionPipeline, atomic_json


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--root',required=True)
    parser.add_argument('--output',required=True)
    parser.add_argument('--company',required=True)
    parser.add_argument('--pdf')
    parser.add_argument('--provider',default='tesseract',choices=['tesseract','rapid-en','rapid-arabic'])
    parser.add_argument('--fallback',choices=['tesseract','rapid-en','rapid-arabic'])
    parser.add_argument('--cancel-file',type=Path)
    parser.add_argument('--filename-rule')
    parser.add_argument('--region',type=float,nargs=4)
    parser.add_argument('--page',type=int,default=1)
    args=parser.parse_args()
    def emit(event): print(json.dumps(event,ensure_ascii=False),flush=True)
    pipeline=RecognitionPipeline(args.root,args.output,args.company,args.provider,args.fallback,
        filename_rule=args.filename_rule,progress=emit,
        cancelled=lambda:bool(args.cancel_file and args.cancel_file.exists()))
    from PySide6.QtCore import QLockFile
    lock=QLockFile(str(pipeline.base/'.ocr-worker.lock'))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        emit(dict(event='error',message='该公司的 OCR 进程正在运行，请等待或取消后重试'))
        return 2
    recovered=pipeline.repository.recover_interrupted(args.company)
    if recovered:emit(dict(event='recovered',jobs=recovered))
    try:
        if args.region:
            if not args.pdf: raise ValueError('局部 OCR 需要 PDF')
            result=pipeline.region(args.pdf,args.page,args.region)
            path=pipeline.base/'region-results'/(__import__('uuid').uuid4().hex+'.json')
            atomic_json(path,[asdict(t) for t in result])
            emit(dict(event='region',path=str(path)))
        elif args.pdf: pipeline.recognize(args.pdf)
        else:
            results=pipeline.batch()
            emit(dict(event='done',succeeded=len(results),failed=len(pipeline.batch_errors)))
            return 1 if pipeline.batch_errors else 0
        emit(dict(event='done',succeeded=1,failed=0))
    except InterruptedError as exc:
        emit(dict(event='cancelled',message=str(exc)))
    except Exception as exc:
        emit(dict(event='error',message=str(exc)))
        return 1
    return 0


if __name__=='__main__':
    sys.exit(main())

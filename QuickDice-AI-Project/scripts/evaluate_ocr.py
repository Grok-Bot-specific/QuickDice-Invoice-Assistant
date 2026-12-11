"""Evaluate only explicitly confirmed independent ground truth."""
import argparse
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from quickdice.ocr.evaluation import evaluate

parser=argparse.ArgumentParser()
parser.add_argument('predicted',type=Path)
parser.add_argument('truth',type=Path)
args=parser.parse_args()
print(json.dumps(evaluate(json.loads(args.predicted.read_text('utf-8')),json.loads(args.truth.read_text('utf-8'))),ensure_ascii=False,indent=2))

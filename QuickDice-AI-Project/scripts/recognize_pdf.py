"""CLI entry point using the same local OCR worker as the GUI."""
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from quickdice.ocr.worker import main
if __name__=='__main__':raise SystemExit(main())

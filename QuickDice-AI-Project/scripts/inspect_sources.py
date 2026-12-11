"""Read-only source inspection and baseline hash manifest; no source writes."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from quickdice.recognition import LocalPdfReader
from quickdice.scanner import PROJECT_ROOT, SOURCE_DIRS


def main():
    from openpyxl import load_workbook
    files = []
    for directory in SOURCE_DIRS:
        for path in sorted((PROJECT_ROOT / directory).rglob("*")):
            if not path.is_file():
                continue
            entry = {"path": str(path.relative_to(PROJECT_ROOT)), "bytes": path.stat().st_size,
                     "sha256": sha256(path.read_bytes()).hexdigest()}
            if path.suffix == ".md":
                entry["blank"] = not path.read_text(encoding="utf-8-sig").strip()
            elif path.suffix.lower() == ".pdf":
                pdf = LocalPdfReader().extract(path)
                entry.update(pages=pdf.pages, text_chars=len(pdf.text), needs_ocr=pdf.needs_ocr)
            elif path.suffix == ".xlsx":
                book = load_workbook(path, read_only=True, data_only=True)
                entry["sheets"] = [{"name": s.title, "rows": s.max_row, "columns": s.max_column,
                    "headers": list(next(s.iter_rows(max_row=1, values_only=True)))} for s in book]
                book.close()
            files.append(entry)
    destination = PROJECT_ROOT / "docs" / "source-inventory.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        previous = json.loads(destination.read_text(encoding="utf-8"))
        before = {item["path"]: item["sha256"] for item in previous["files"]}
        after = {item["path"]: item["sha256"] for item in files}
        if before != after:
            raise RuntimeError("原始资料发生变化；未覆盖原始清单")
        print(f"Source integrity verified: {len(files)} files unchanged")
    else:
        destination.write_text(json.dumps({"read_only": True, "files": files}, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Source inventory created: {len(files)} files")
    print(json.dumps([{k: v for k, v in item.items() if k in {"path", "pages", "text_chars", "needs_ocr", "blank"}}
                      for item in files if "pages" in item or "blank" in item], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

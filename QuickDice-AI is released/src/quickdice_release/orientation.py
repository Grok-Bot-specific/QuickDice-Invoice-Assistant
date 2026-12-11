"""发票页面方向检测与自动转正（支持 90/180/270 度翻转与英/阿双向排版）。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

ARABIC_RE = re.compile(r"[\u0600-\u06FF]")
LATIN_RE = re.compile(r"[A-Za-z]")


@dataclass(frozen=True)
class OrientationInfo:
    rotation_needed: int
    reading_direction: str
    source_path: str
    upright_path: str


def detect_reading_direction(text: str) -> str:
    if not text:
        return "ltr"
    ar = len(ARABIC_RE.findall(text))
    en = len(LATIN_RE.findall(text))
    if ar > en * 1.5 and ar >= 10:
        return "rtl"
    if en > ar * 1.5 and en >= 10:
        return "ltr"
    if ar > 0 and en > 0:
        return "mixed"
    return "rtl" if ar > en else "ltr"


def detect_page_rotation_from_pdf(pdf_path: Path | str, page_index: int = 0) -> tuple[int, str]:
    try:
        import pymupdf as fitz
    except Exception:
        return 0, "ltr"

    path = Path(pdf_path)
    if not path.is_file():
        return 0, "ltr"

    try:
        doc = fitz.open(str(path))
    except Exception:
        return 0, "ltr"

    try:
        if page_index >= len(doc):
            return 0, "ltr"
        page = doc[page_index]
        text = page.get_text("text") or ""
        direction = detect_reading_direction(text)

        info = page.get_text("dict")
        dirs = []
        for block in info.get("blocks", []):
            for line in block.get("lines", []):
                d = line.get("dir")
                if d:
                    dirs.append((round(d[0]), round(d[1])))

        if dirs:
            top_dir = max(set(dirs), key=dirs.count)
            mapping = {
                (1, 0): 0,
                (-1, 0): 180,
                (0, -1): 90,
                (0, 1): 270,
            }
            return mapping.get(top_dir, 0), direction

        rect = page.rect
        if rect.width > rect.height * 1.15:
            return 90, direction
        return 0, direction
    finally:
        doc.close()


def ensure_upright_pdf(pdf_path: Path | str, work_dir: Path | str) -> OrientationInfo:
    """如检测到页面翻转，在 work_dir 生成转正后的临时 PDF 副本（绝不改动原发票）。"""
    src = Path(pdf_path)
    angle, direction = detect_page_rotation_from_pdf(src, 0)
    if angle == 0:
        return OrientationInfo(0, direction, str(src), str(src))

    try:
        import pymupdf as fitz
    except Exception:
        return OrientationInfo(angle, direction, str(src), str(src))

    out_dir = Path(work_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    upright = out_dir / f"{src.stem}.upright{src.suffix}"
    try:
        doc = fitz.open(str(src))
        for page in doc:
            page.set_rotation((page.rotation + angle) % 360)
        doc.save(str(upright))
        doc.close()
        return OrientationInfo(angle, direction, str(src), str(upright))
    except Exception:
        return OrientationInfo(angle, direction, str(src), str(src))

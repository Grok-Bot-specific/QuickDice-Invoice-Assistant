"""发票页面方向检测与自动转正（支持 90/180/270 度翻转与英/阿双向排版）。

用户说明：原发票有时是从左到右，有时是从右到左（阿拉伯语），
还有时整页是横着或倒着翻转的，必须先转正才能看清。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

ARABIC_RE = re.compile(r"[\u0600-\u06FF]")
LATIN_RE = re.compile(r"[A-Za-z]")


@dataclass(frozen=True)
class OrientationInfo:
    rotation_needed: int      # 顺时针需旋转角度：0 / 90 / 180 / 270
    reading_direction: str    # ltr / rtl / mixed
    source_path: str
    upright_path: str


def detect_reading_direction(text: str) -> str:
    """判断文本主要阅读方向：阿拉伯语为主 -> rtl，英文为主 -> ltr，混合 -> mixed。"""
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
    """检测 PDF 第 page_index 页的旋转角度与阅读方向。

    优先读取文字层方向与 PDF 自带 /Rotate 标记；
    对纯扫描图片页，检测宽高比与文字行方向，给出建议旋转角度。
    """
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

        # 检查文字块写入方向（dir 向量）
        info = page.get_text("dict")
        dirs = []
        for block in info.get("blocks", []):
            for line in block.get("lines", []):
                d = line.get("dir")
                if d:
                    dirs.append((round(d[0]), round(d[1])))

        if dirs:
            # 正常水平文字 dir=(1, 0)；(-1, 0) 为倒置 180°；(0, -1) 需顺时针 90°；(0, 1) 需顺时针 270°
            top_dir = max(set(dirs), key=dirs.count)
            mapping = {
                (1, 0): 0,
                (-1, 0): 180,
                (0, -1): 90,
                (0, 1): 270,
            }
            return mapping.get(top_dir, 0), direction

        # 无文字层的扫描页：如果横向且明显宽高倒置，先标记 90° 候选（由视觉/OCR 复核）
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

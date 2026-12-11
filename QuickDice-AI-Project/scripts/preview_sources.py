"""Create small local contact sheets for visual source review; originals stay read-only."""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

root = Path(__file__).resolve().parents[1]
qa = root / "docs" / "qa"
qa.mkdir(parents=True, exist_ok=True)
font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 15)
sources = sorted((root / "Screenshots").glob("*.png"))
sheet = Image.new("RGB", (1260, 290 * ((len(sources) + 2) // 3)), "#f3f1f8")
draw = ImageDraw.Draw(sheet)
for index, path in enumerate(sources):
    with Image.open(path) as original:
        thumb = original.convert("RGB")
        thumb.thumbnail((404, 245))
    x, y = (index % 3) * 420 + 8, (index // 3) * 290 + 8
    sheet.paste(thumb, (x, y))
    draw.text((x, y + 250), path.name[:42], font=font, fill="#302840")
sheet.save(qa / "source-screenshots-contact.png")

import pymupdf
pdfs = sorted((root / "Sample-Invoices").rglob("*.pdf"))
sheet = Image.new("RGB", (1800, 940), "#f3f1f8")
draw = ImageDraw.Draw(sheet)
for index, path in enumerate(pdfs):
    with pymupdf.open(path) as document:
        pixmap = document[0].get_pixmap(matrix=pymupdf.Matrix(0.8, 0.8))
        thumb = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
        thumb.thumbnail((350, 880))
    x = index * 360 + 5
    sheet.paste(thumb, (x, 5))
    draw.text((x, 900), path.name[:30], font=font, fill="#302840")
sheet.save(qa / "source-pdf-contact.png")
print("Local visual previews created under docs/qa; source files unchanged")

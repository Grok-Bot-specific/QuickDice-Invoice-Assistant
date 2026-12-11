"""2026-12-07 实测：倒置扫描票（0523、S20261126-471/472）发给 DeepSeek 一个字段读不出。发送前要先转正。"""
import base64
import hashlib
import io

import pymupdf
from PIL import Image

from quickdice import fast_ai


def _scan_pdf(tmp_path):
    # 只有图片、没有文字层的「扫描页」：上半黑、下半白
    img = Image.new("RGB", (200, 300), "white")
    img.paste((0, 0, 0), (0, 0, 200, 150))
    buf = io.BytesIO(); img.save(buf, "PNG")
    doc = pymupdf.open(); page = doc.new_page(width=200, height=300)
    page.insert_image(page.rect, stream=buf.getvalue())
    path = tmp_path / "scan.pdf"; doc.save(path); doc.close()
    return path


def _first_image(path, tmp_path):
    res = fast_ai.prepare_input(pdf=path, root=tmp_path, company="2", expected_company="2",
                                expected_sha=hashlib.sha256(path.read_bytes()).hexdigest(), provider="deepseek",
                                model="m", capabilities={"image": True}, authorized=True, prompt="p", output_limit=10)
    data = next(p["inlineData"]["data"] for p in res["body"]["contents"][0]["parts"] if "inlineData" in p)
    return Image.open(io.BytesIO(base64.b64decode(data))).convert("L")


def test_upside_down_scan_is_rotated_before_sending(tmp_path, monkeypatch):
    path = _scan_pdf(tmp_path)
    monkeypatch.setattr(fast_ai, "_upside_down", lambda page: True)
    img = _first_image(path, tmp_path)
    assert img.getpixel((img.width // 2, img.height // 10)) > 200   # 转过来后上面是白的


def test_upright_scan_untouched(tmp_path, monkeypatch):
    path = _scan_pdf(tmp_path)
    monkeypatch.setattr(fast_ai, "_upside_down", lambda page: False)
    img = _first_image(path, tmp_path)
    assert img.getpixel((img.width // 2, img.height // 10)) < 60

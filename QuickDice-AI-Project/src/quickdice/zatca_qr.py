"""ZATCA 发票二维码交叉校验：不调模型、不花钱的确定性第二来源。

为什么要有它（2026-11-22 实测）：
沙特电子发票按 ZATCA 规定印二维码，内容是 Base64(TLV)，至少含
  1 卖方名称 / 2 卖方 VAT / 3 开票时间 / 4 含税总额 / 5 税额。
18 张真实样票里 14 张能解出 ZATCA 码，凡是有识别结果可对照的 8 张，码里的 VAT
与 AI 识别全部一致。它和 R-48「二次复验」互补：复验是再问一次模型，二维码是票面
自带的机器可读数据。

契约（与 docs/AI-PHASE-RULES.md 一致）：
  · 票面印刷内容仍是权威，二维码只做**交叉核对**，绝不回写、绝不覆盖识别结果；
  · 不一致只产生 issue 文本，不阻断生成、不阻断录票（全自动链路不能因此停下）；
  · 解不出码（没印 / 扫描太糊 / 依赖缺失）不算问题，只记 status。

解码器顺序（实测覆盖率决定）：
  zxing-cpp（灰度图）→ OpenCV QRCodeDetector（Otsu 二值化）→ WeChat QR（仅当装了
  opencv-contrib 才有）。zxing 灰度能解 13/14；0005-50406 只有 WeChat 能解。
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

# 结果缓存的版本号：改了解码逻辑就 +1，旧缓存自动失效
CACHE_VERSION = 1
TAGS = {1: "seller_name", 2: "seller_vat", 3: "timestamp", 4: "invoice_total", 5: "vat_amount"}
AMOUNT_TOLERANCE = Decimal("0.01")
_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")


# ── TLV ──────────────────────────────────────────────────────────────

def decode_tlv(text: str) -> dict | None:
    """Base64(TLV) → {字段名: 文本}。不是 ZATCA 码（广告链接、测试串）返回 None。

    TLV 每段是 1 字节 tag + 1 字节长度 + UTF-8 值；必须至少有卖方名称和 VAT。
    """
    try:
        raw = base64.b64decode(str(text).strip(), validate=False)
    except (ValueError, TypeError):
        return None
    fields: dict[int, bytes] = {}
    i = 0
    while i + 2 <= len(raw):
        tag, size = raw[i], raw[i + 1]
        if tag == 0 or i + 2 + size > len(raw):
            return None
        fields[tag] = raw[i + 2:i + 2 + size]
        i += 2 + size
    if 1 not in fields or 2 not in fields:
        return None
    out = {}
    for tag, name in TAGS.items():
        if tag in fields:
            out[name] = fields[tag].decode("utf-8", "replace").strip()
    return out


# ── 解码 ─────────────────────────────────────────────────────────────

def _decoders():
    """按实测覆盖率排序的解码器列表；缺依赖的自动跳过。"""
    found = []
    try:
        import zxingcpp

        def zx(gray):
            return [r.text for r in zxingcpp.read_barcodes(
                gray, formats=zxingcpp.BarcodeFormat.QRCode, try_rotate=True, try_downscale=True)]
        found.append(("zxing", zx))
    except ImportError:
        pass
    try:
        import cv2
        detector = cv2.QRCodeDetector()

        def cv(gray):
            binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1]
            text = detector.detectAndDecode(binary)[0]
            return [text] if text else []
        found.append(("opencv", cv))
        if hasattr(cv2, "wechat_qrcode_WeChatQRCode"):
            wechat = cv2.wechat_qrcode_WeChatQRCode()

            def wc(gray):
                return list(wechat.detectAndDecode(cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR))[0])
            found.append(("wechat", wc))
    except ImportError:
        pass
    return found


def _gray(pix):
    import numpy as np
    a = np.frombuffer(pix.samples, np.uint8).reshape(pix.h, pix.w, pix.n)
    if pix.n == 1:
        return np.ascontiguousarray(a[:, :, 0])
    # 必须用 uint32：255×587 超出 uint16 上限，溢出后灰度图被破坏（2026-11-22 实测漏扫 8 张）
    rgb = a[:, :, :3].astype(np.uint32)
    return np.ascontiguousarray(((rgb[:, :, 0] * 299 + rgb[:, :, 1] * 587 + rgb[:, :, 2] * 114) // 1000).astype(np.uint8))


def _images(doc, pages):
    """先给内嵌原图（分辨率最高、最省时），再给 200/300 dpi 渲染图。"""
    import pymupdf
    for pno in pages:
        page = doc[pno]
        for xref, *_ in page.get_images(full=True):
            try:
                pix = pymupdf.Pixmap(doc, xref)
                if pix.colorspace and pix.colorspace.n not in (1, 3):
                    pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
                if min(pix.w, pix.h) >= 60:
                    yield f"p{pno + 1}-img", pix
            except Exception:
                continue
        for dpi in (200, 300):
            yield f"p{pno + 1}-{dpi}dpi", page.get_pixmap(dpi=dpi)


def scan_pdf(path: Path | str, max_pages: int = 2) -> dict:
    """扫 PDF 前几页 + 最后一页，返回第一枚 ZATCA 码。

    返回 {"status": ok|no_qr|non_zatca|unavailable|error, "fields", "decoder", "other"}。
    """
    decoders = _decoders()
    if not decoders:
        return {"status": "unavailable", "fields": {}, "decoder": "", "other": "未安装 zxing-cpp / opencv"}
    try:
        import pymupdf
        doc = pymupdf.open(str(path))
    except Exception as exc:
        return {"status": "error", "fields": {}, "decoder": "", "other": f"{type(exc).__name__}: {exc}"}
    try:
        pages = list(dict.fromkeys([*range(min(max_pages, doc.page_count)), doc.page_count - 1]))
        other = ""
        for where, pix in _images(doc, [p for p in pages if p >= 0]):
            gray = _gray(pix)
            for name, decode in decoders:
                try:
                    texts = decode(gray)
                except Exception:
                    continue
                for text in texts:
                    fields = decode_tlv(text)
                    if fields:
                        return {"status": "ok", "fields": fields, "decoder": f"{name}@{where}", "other": ""}
                    other = other or str(text)[:80]
        return {"status": "non_zatca" if other else "no_qr", "fields": {}, "decoder": "", "other": other}
    finally:
        doc.close()


# ── 比对 ─────────────────────────────────────────────────────────────

def _digits(value) -> str:
    return re.sub(r"\D", "", str(value or "").translate(_ARABIC_DIGITS))


def _amount(value) -> Decimal | None:
    text = re.sub(r"[^\d.\-]", "", str(value or "").translate(_ARABIC_DIGITS).replace(",", ""))
    if not text:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def _day(value) -> date | None:
    match = re.search(r"(\d{4})-(\d{2})-(\d{2})", str(value or ""))
    if not match:
        return None
    try:
        return date(int(match[1]), int(match[2]), int(match[3]))
    except ValueError:
        return None


def compare(fields: dict, *, supplier_vat=None, invoice_total=None, vat_amount=None,
            invoice_date=None, company_vat: str = "") -> list[dict]:
    """二维码字段 vs 识别结果。只报不一致，两边任一为空的字段不比。"""
    found: list[dict] = []
    qr_vat, our_vat = _digits(fields.get("seller_vat")), _digits(supplier_vat)
    if qr_vat and our_vat and qr_vat != our_vat:
        buyer = bool(company_vat) and our_vat == _digits(company_vat)
        found.append({
            "field": "supplier_vat", "label": "二维码VAT不符", "qr": qr_vat, "recognized": our_vat,
            "note": "识别把买方（本公司）VAT 当成了供应商（R-45）" if buyer else "",
        })
    for key, label, ours in (("invoice_total", "二维码总额不符", invoice_total),
                             ("vat_amount", "二维码税额不符", vat_amount)):
        a, b = _amount(fields.get(key)), _amount(ours)
        if a is not None and b is not None and abs(a - b) > AMOUNT_TOLERANCE:
            found.append({"field": key, "label": label, "qr": str(a), "recognized": str(b), "note": ""})
    qr_day, our_day = _day(fields.get("timestamp")), _day(invoice_date)
    # 二维码时间可能是 UTC（带 Z），沙特是 UTC+3，跨午夜会差一天，所以只报差 >1 天的
    if qr_day and our_day and abs((qr_day - our_day).days) > 1:
        found.append({"field": "invoice_date", "label": "二维码日期不符",
                      "qr": qr_day.isoformat(), "recognized": our_day.isoformat(), "note": ""})
    return found


# ── 带缓存的入口 ──────────────────────────────────────────────────────

def load_cache(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError):
        return {}


def check(pdf_path, *, supplier_vat=None, invoice_total=None, vat_amount=None,
          invoice_date=None, company_vat: str = "", cache: dict | None = None) -> dict:
    """解码（按 PDF 内容 SHA 缓存）+ 比对。cache 由调用方负责持久化。"""
    path = Path(str(pdf_path or ""))
    if not str(pdf_path or "").strip() or not path.is_file():
        return {"status": "no_pdf", "fields": {}, "decoder": "", "other": "", "mismatches": []}
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    key = f"v{CACHE_VERSION}:{sha}"
    scanned = (cache or {}).get(key)
    # 依赖缺失 / 打开失败不进缓存：装好依赖后下次自动重扫
    if scanned is None:
        scanned = scan_pdf(path)
        if cache is not None and scanned["status"] in ("ok", "no_qr", "non_zatca"):
            cache[key] = scanned
    result = dict(scanned)
    result["mismatches"] = compare(scanned.get("fields") or {}, supplier_vat=supplier_vat,
                                   invoice_total=invoice_total, vat_amount=vat_amount,
                                   invoice_date=invoice_date, company_vat=company_vat)
    return result


def check_many(items: list[dict], cache_path: Path | str, company_vat: str = "") -> dict[str, dict]:
    """批量入口：items 每项含 invoice_no / source_pdf / 比对字段。缓存一次读一次写。"""
    cache_file = Path(cache_path)
    cache = load_cache(cache_file)
    before = len(cache)
    out = {}
    for item in items:
        out[str(item.get("invoice_no"))] = check(
            item.get("source_pdf"), supplier_vat=item.get("supplier_vat"),
            invoice_total=item.get("invoice_total"), vat_amount=item.get("vat_amount"),
            invoice_date=item.get("invoice_date"), company_vat=company_vat, cache=cache)
    if len(cache) != before:
        from .paths import atomic_write_text
        atomic_write_text(cache_file, json.dumps(cache, ensure_ascii=False, indent=1))
    return out

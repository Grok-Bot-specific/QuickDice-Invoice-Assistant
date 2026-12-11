"""Swappable local PDF/OCR/AI contracts. No external AI request in phase 1."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Protocol

from .domain import InvoiceItem


@dataclass(frozen=True)
class PdfText:
    pages: int
    text: str
    needs_ocr: bool


class OcrProvider(Protocol):
    def extract(self, path: Path) -> str: ...


class RecognitionProvider(Protocol):
    def recognize(self, path: Path) -> "RecognizedInvoice": ...


@dataclass(frozen=True)
class RecognizedInvoice:
    invoice_number: str
    invoice_date: date
    items: list[InvoiceItem]
    supplier_name: str = ""
    purchase_account: str = ""
    simulated: bool = True


class LocalPdfReader:
    def extract(self, path: Path) -> PdfText:
        import pymupdf
        with pymupdf.open(path) as document:
            if document.needs_pass:
                raise ValueError("PDF 受密码保护，需人工处理")
            texts = [page.get_text() for page in document]
            text = "\n".join(texts)
            # Mixed PDFs with any non-text page also require OCR/review.
            return PdfText(len(texts), text, not texts or any(len(t.strip()) < 20 for t in texts))


class UnconfiguredOcr:
    def extract(self, path: Path) -> str:
        raise NotImplementedError("OCR 尚未接入；扫描件须人工复核")


class LocalModelProvider:
    def recognize(self, path: Path) -> RecognizedInvoice:
        raise NotImplementedError("本地模型尚未接入，第一阶段请使用明确标注的模拟识别")


class GptApiProvider:
    def recognize(self, path: Path) -> RecognizedInvoice:
        raise PermissionError("第一阶段禁止外传公司资料，GPT API 请求已禁用")


class SimulatedRecognizer:
    """Synthetic fields do not depend on real PDF text or its filename."""
    def __init__(self, original_date: date, stock_group: str = "Goods"):
        self.original_date = original_date
        self.stock_group = stock_group

    def recognize(self, path: Path) -> RecognizedInvoice:
        return RecognizedInvoice(
            invoice_number="SIMULATED-" + path.stem,
            invoice_date=self.original_date,
            items=[
                InvoiceItem("[模拟商品] DEMO item 1", 1, Decimal("25.50"), "Unit", Decimal("2"), self.stock_group),
                InvoiceItem("[模拟商品] DEMO item 2", 1, Decimal("10.00"), "Packet", Decimal("3"), self.stock_group),
            ],
            supplier_name="DEMO SUPPLIER (SIMULATED)",
            purchase_account="DEMO PURCHASE (SIMULATED)",
        )

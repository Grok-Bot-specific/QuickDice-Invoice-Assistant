from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Protocol


class PageKind(StrEnum):
    TEXT = 'Text PDF'
    SCANNED = 'Scanned PDF'
    MIXED = 'Mixed PDF'
    LOW_QUALITY = 'Low Quality PDF'


@dataclass
class Token:
    text: str
    box: list[float]  # normalized, unprocessed rendered page, x0 y0 x1 y1
    confidence: float | None
    provider: str
    page: int
    raw_text: str | None = None
    operation: str = 'ocr'


@dataclass
class PageResult:
    number: int
    kind: str
    width: int
    height: int
    image: str
    tokens: list[Token] = field(default_factory=list)
    embedded: list[Token] = field(default_factory=list)
    quality: dict = field(default_factory=dict)
    attempts: list[dict] = field(default_factory=list)
    elapsed: float = 0
    cached: bool = False


@dataclass
class Value:
    value: str | None = None
    source: str = 'structured'  # ocr / structured / local_reference / rule / manual
    evidence: list[Token] = field(default_factory=list)
    status: str = 'needs_review'
    issues: list[str] = field(default_factory=list)
    candidates: list[str] = field(default_factory=list)
    prior_values: list[dict] = field(default_factory=list)
    rechecks: list[dict] = field(default_factory=list)
    candidate_records: list[dict] = field(default_factory=list)
    pdf_verified: dict | None = None
    manual_corrections: list[dict] = field(default_factory=list)
    presence: str = 'unknown'  # item Code column_present / unknown; absence is a human decision


BASIC_FIELDS = ('supplier_invoice_no', 'invoice_date', 'supplier_name', 'supplier_vat_number',
                'supplier_address', 'currency', 'amount_before_tax', 'vat_amount', 'invoice_total')
SUPPLIER_FIELDS = ('account_head_name', 'street_name', 'additional_address', 'building_number',
                   'additional_number', 'postal_code', 'client_city', 'province_state',
                   'district_neighborhood', 'other_id_type', 'supplier_other_id', 'country_code')
ITEM_FIELDS = ('description', 'quantity', 'unit_price', 'uom', 'unit', 'line_amount', 'vat',
               'classification_basis', 'item_code', 'discount',
               'discounted_unit_price', 'vat_rate', 'gross_amount', 'serial_no')


@dataclass
class Invoice:
    source_pdf: str
    sha256: str
    company_id: str
    pages: list[PageResult]
    fields: dict[str, Value] = field(default_factory=dict)
    items: list[dict[str, Value]] = field(default_factory=list)
    filename_candidates: dict = field(default_factory=dict)
    issues: list[str] = field(default_factory=list)
    schema_version: str = '2A.1'
    extractor: str = 'layout-rules-v1 (experimental; no LLM configured)'
    purchase_voucher_no: None = None
    simulated: bool = False
    status: str = 'needs_review'
    tables: list[dict] = field(default_factory=list)
    checks: list[dict] = field(default_factory=list)
    erp_values: dict = field(default_factory=dict)

    def to_dict(self):
        from .provenance import isolate_sources
        return isolate_sources(asdict(self))


class OcrProvider(Protocol):
    name: str
    fingerprint: str

    def recognize(self, image, page: int) -> list[Token]: ...


class VisionProvider(Protocol):
    """Future local / explicitly authorized remote multimodal adapter."""
    def extract(self, pages: list[PageResult]) -> dict: ...


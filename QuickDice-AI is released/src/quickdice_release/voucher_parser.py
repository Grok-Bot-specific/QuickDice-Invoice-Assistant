"""原发票文件名解析：提取 ERP 凭证号（含后缀补全）与发票号。"""
from __future__ import annotations

from dataclasses import dataclass
import re

FULL_VOUCHER_RE = re.compile(r"(PUR-\d{4}-\d{4,8})", re.IGNORECASE)
LEADING_SUFFIX_RE = re.compile(r"^(?P<suffix>\d{5,7})(?:(?=[=\s_—\-])|$)")
EQUALS_RE = re.compile(r"^(?P<head>[^=]+)=(?P<mid>[^=]+)=(?P<tail>.+)$")
DOUBLE_DASH_RE = re.compile(r"^(?P<head>\d{4,7})——(?P<rest>.+)$")
TRAILING_DATE_RE = re.compile(r"[\s_\-]+(?:\d{4}[-.]\d{1,2}[-.]\d{1,2}|\d{8})$")


@dataclass(frozen=True)
class ParsedFilename:
    voucher_no: str
    voucher_source: str  # full / suffix_expanded / missing
    invoice_no: str


def normalize_prefix(voucher_prefix: str) -> str:
    """补上结尾的横线；没填前缀返回空串（不猜年份，否则会定位到别的年份的票）。"""
    prefix = (voucher_prefix or "").strip().upper()
    if prefix and not prefix.endswith("-"):
        prefix += "-"
    return prefix


def expand_voucher_no(raw: str, voucher_prefix: str = "") -> tuple[str, str]:
    """把完整凭证号或后缀数字规整成 PUR-YYYY-NNNNNN。"""
    text = (raw or "").strip()
    if not text:
        return "", "missing"
    full = FULL_VOUCHER_RE.search(text)
    if full:
        return full.group(1).upper(), "full"
    digits = re.fullmatch(r"\d{5,7}", text)
    prefix = normalize_prefix(voucher_prefix)
    if digits and prefix:
        return f"{prefix}{text}", "suffix_expanded"
    return "", "missing"


def parse_invoice_filename(stem: str, voucher_prefix: str = "") -> ParsedFilename:
    """从不含扩展名的文件名解析凭证号和候选发票号。"""
    name = (stem or "").strip()
    if not name or name.startswith("._"):
        return ParsedFilename("", "missing", "")

    m_eq = EQUALS_RE.match(name)
    if m_eq:
        head = m_eq.group("head").strip()
        tail = m_eq.group("tail").strip()
        vno, src = expand_voucher_no(head, voucher_prefix)
        return ParsedFilename(vno, src, tail)

    m_dd = DOUBLE_DASH_RE.match(name)
    if m_dd:
        head = m_dd.group("head").strip()
        rest = TRAILING_DATE_RE.sub("", m_dd.group("rest").strip()).strip(" -_")
        vno, src = expand_voucher_no(head, voucher_prefix)
        return ParsedFilename(vno, src, rest)

    m_full = FULL_VOUCHER_RE.search(name)
    if m_full:
        vno = m_full.group(1).upper()
        rest = name.replace(m_full.group(0), " ")
        rest = TRAILING_DATE_RE.sub("", rest).strip(" =_-—")
        return ParsedFilename(vno, "full", rest)

    m_suf = LEADING_SUFFIX_RE.match(name)
    if m_suf:
        suffix = m_suf.group("suffix")
        vno, src = expand_voucher_no(suffix, voucher_prefix)
        rest = name[m_suf.end():].strip(" =_-—")
        rest = TRAILING_DATE_RE.sub("", rest).strip(" =_-—")
        return ParsedFilename(vno, src, rest)

    inv = TRAILING_DATE_RE.sub("", name).strip(" _-")
    return ParsedFilename("", "missing", inv)

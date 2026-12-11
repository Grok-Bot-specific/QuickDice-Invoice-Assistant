"""Build a reviewed ERP payload from the existing extraction and batch indexes."""
from __future__ import annotations

from dataclasses import replace
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Any

from ..domain import CompanyConfig, apply_dates
from ..ocr.provenance import audit_confirmations, confirmation_valid
from ..references import Match, ReferenceBundle, ReferenceRecord, match_exact
from .models import ErpInvoicePayload, ErpLine, clean_text, decimal_text
from .stock_groups import infer_stock_group

DEFAULT_CURRENCY = "SAR"


UNIT_RULES = (
    (("m3", "cbm", "cubic"), "M3"),
    (("m2", "sqm", "square meter"), "M2"),
    (("kg", "kilogram"), "KG"),
    (("ton", "mt"), "TON"),
    (("roll", "coil"), "ROLL"),
    (("set",), "SET"),
    (("box",), "BOX"),
    (("bag",), "BAG"),
    (("litre", "liter", "ltr"), "LTR"),
)


def infer_unit(description: str) -> str:
    """Discrete goods default to PCS; explicit units in the text win."""
    text = (description or "").casefold()
    for keywords, unit in UNIT_RULES:
        if any(keyword in text for keyword in keywords):
            return unit
    return "PCS"

TANGIBLE_GROUPS = {"Goods", "Goods2", "Material", "Equipments Spare Parts"}
MATERIALS_ACCOUNT_NAME = "purchase of materials"


def _line_quantity(item) -> object:
    quantity = decimal_text(item.get("quantity"))
    if quantity is not None:
        return quantity
    amount = decimal_text(item.get("line_amount") or item.get("amount"))
    return decimal_text(1) if amount not in (None, 0) else decimal_text(0)


def _line_price(item) -> object:
    price = decimal_text(item.get("unit_price"))
    if price is not None:
        return price
    amount = decimal_text(item.get("line_amount") or item.get("amount"))
    quantity = decimal_text(item.get("quantity"))
    if amount is None:
        return decimal_text(0)
    if quantity in (None, 0):
        return amount
    return (amount / quantity).quantize(decimal_text("0.0001"))


def _supplier_by_tokens(name: str, records: list[ReferenceRecord]) -> Match:
    tokens = {token for token in re.findall(r"[a-z0-9]{4,}", clean_text(name).casefold())}
    if len(tokens) < 2:
        return Match(name, "unmatched")
    best: list[tuple[int, ReferenceRecord]] = []
    top = 0
    for record in records:
        other = set(re.findall(r"[a-z0-9]{4,}", clean_text(record.name).casefold()))
        score = len(tokens & other)
        if score > top:
            top = score
            best = [(score, record)]
        elif score == top and score >= 2:
            best.append((score, record))
    if top >= 2 and len(best) == 1:
        return Match(name, "exact", best[0][1].code, best[0][1].name)
    return Match(name, "ambiguous" if top >= 2 else "unmatched")


def _supplier_by_vat_and_name(vat: str, name: str, records: list[ReferenceRecord]) -> Match:
    target = vat.replace(" ", "")
    pool = [record for record in records if (getattr(record, "vat", "") or "").replace(" ", "") == target]
    if not pool:
        return Match(name, "unmatched")
    if len(pool) == 1:
        # VAT 是税务登记号，属于唯一键。唯一命中即认定，
        # 名称差异（阿语/英文/缩写/票面拼写）不作为否决依据——
        # 否则阿语票面配英文台账会永远匹配不上。
        return Match(name, "exact", pool[0].code, pool[0].name)

    def squash(value: str) -> str:
        return re.sub(r"[^0-9a-z\u0600-\u06ff]+", "", clean_text(value).casefold())

    wanted = squash(name)
    hits = [record for record in pool if wanted and (wanted in squash(record.name) or squash(record.name) in wanted)]
    if len(hits) == 1:
        return Match(name, "exact", hits[0].code, hits[0].name)
    # 同一 VAT 登记了多个台账（ERP 重复建档），把候选全部带出，
    # 由执行层逐个打开详情页比较完整度后择优。
    codes = tuple(record.code for record in (hits or pool))
    return Match(name, "ambiguous", candidates=codes)


SERVICE_ACCOUNT_NAMES = {
    "Rental Services": "hiring of support services",
    "Project Support Services": "hiring of support services",
    "Services": "manpower services",
    "Technical Services": "manpower services",
}


def _account_by_name(references: ReferenceBundle, name: str) -> str:
    for record in references.purchase_accounts:
        if clean_text(record.name).casefold() == name:
            return record.code
    return ""


def default_purchase_account(references: ReferenceBundle, lines) -> str:
    """Pick a purchase account from the line stock groups when the invoice prints none."""
    rows = list(lines)
    if not rows:
        return ""
    groups = {line.stock_group for line in rows}
    if groups <= TANGIBLE_GROUPS:
        return _account_by_name(references, MATERIALS_ACCOUNT_NAME)
    for group in ("Project Support Services", "Rental Services", "Services", "Technical Services"):
        if group in groups:
            return _account_by_name(references, SERVICE_ACCOUNT_NAMES[group])
    return ""


def normalized_match(query: str, records: list[ReferenceRecord]) -> Match | None:
    """Match when only spacing/punctuation differs, e.g. 'PP 12' vs 'PP12'."""
    def squash(value: str) -> str:
        return re.sub(r"[^0-9a-z\u0600-\u06ff]+", "", clean_text(value).casefold())

    target = squash(query)
    if not target:
        return None
    hits = [record for record in records if target in {squash(record.name), squash(record.code)}]
    if len(hits) == 1:
        return Match(query, "exact", hits[0].code, hits[0].name)
    return None


DATE_FORMATS = (
    "%Y-%m-%d",     # 2026-10-18
    "%d-%b-%Y",     # 18-Oct-2026
    "%d/%m/%Y",     # 18/10/2026
    "%m/%d/%Y",     # 10/31/2026（沙特发票常用美式）
    "%d-%m-%Y",     # 18-10-2026
    "%Y/%m/%d",     # 2026/10/18
    "%d.%m.%Y",     # 18.10.2026 ← 沙特扫描件最常见，原来漏了
    "%d %b %Y",     # 30 Oct 2026
    "%d %B %Y",     # 30 October 2026
    "%b %d, %Y",    # Oct 30, 2026
    "%B %d, %Y",    # October 05, 2026（2026-11-25 实测 2026_4145 报「无法识别日期」）
    "%B %d %Y",     # October 05 2026
    "%b %d %Y",     # Oct 05 2026
    "%d %b, %Y",    # 30 Oct, 2026
    "%b-%Y-%d",     # Nov-2026-03（2026-12-03 实测 001504-200-26 票面这么印）
    # 两位数年份放最后（2026-11-24 实测 8210177363 票面「29-Oct-26」录入时报「无法识别日期」）
    "%d-%b-%y",     # 29-Oct-26
    "%d %b %y",     # 29 Oct 26
    "%d/%m/%y",     # 29/10/26
)


def parse_date(value: Any) -> date:
    """把票面上的各种日期写法解析成 date。

    原来这里先 text.split("T")[0].split(" ")[0]，把 "30 Oct 2026" 截成了 "30"，
    导致 7 票全部 ValueError: Invalid isoformat string（2026-11-20 用户截图）。
    现在改成：先试完整串，再试去掉时间部分的形式，且只把真正像日期的片段当候选。
    """
    if isinstance(value, date):
        return value
    text = clean_text(value)
    if not text:
        raise ValueError("日期为空")
    from datetime import datetime

    candidates = [text]
    # 带时间的写法人造候选：2026-10-15T19:34:15 / 2026-10-15 19:34:15
    for sep in ("T", " "):
        if sep in text:
            head = text.split(sep)[0].strip()
            if head and head != text:
                candidates.append(head)
    # 时间在前、日期在后（2026-11-25 实测 261602091 票面「16:25:33 30/07/2026」）：逐段试，跳过带冒号的时间段
    for part in text.split():
        if ":" not in part and part != text:
            candidates.append(part.strip(","))
    for candidate in dict.fromkeys(candidates):
        try:
            return date.fromisoformat(candidate)
        except ValueError:
            pass
        for fmt in DATE_FORMATS:
            try:
                return datetime.strptime(candidate, fmt).date()
            except ValueError:
                continue
    # R-83（用户 2026-11-25）：内置格式都认不出时，交 AI 把这串日期文字规整成 YYYY-MM-DD；AI 也给不出才报错
    guessed = _ai_parse_date(text)
    if guessed is not None:
        return guessed
    raise ValueError(f"无法识别日期：{text}")


_AI_DATE_CACHE: dict[str, Any] = {}


def _ai_parse_date(text: str):
    """日期兜底：只让模型「读」这串文字（不推断、不补全），返回 date 或 None。

    校验：返回必须是 YYYY-MM-DD；原文里有 4 位年份时必须与之相同；原文里的日数字必须出现在原文里。
    同一串文字只问一次（进程内缓存），失败不抛错。环境变量 QUICKDICE_NO_AI_DATE=1 时关闭（测试用）。"""
    import os
    import re as _re
    from datetime import datetime
    if os.environ.get("QUICKDICE_NO_AI_DATE") == "1":
        return None
    if text in _AI_DATE_CACHE:
        return _AI_DATE_CACHE[text]
    result = None
    try:
        from ..vision.deepseek import DeepSeekProvider
        from .ai_rules import RULES_CONTEXT
        from .units import DEFAULT_MODEL, _key
        body = {
            "messages": [
                {"role": "system", "content": RULES_CONTEXT + "\n任务：把发票上的一个日期文字规整成 ISO 日期。"
                 "只读原文，不推断、不补全；原文没有年份或看不出是哪一天就返回空。"
                 "沙特发票里 a/b/yyyy 写法以 日/月/年 为主，除非 b>12。"
                 '严格输出 JSON：{"date":"YYYY-MM-DD"} 或 {"date":""}'},
                {"role": "user", "content": text[:80]},
            ],
            "response_format": {"type": "json_object"},
            "temperature": 0,
            "max_tokens": 40,
        }
        data, _meta = DeepSeekProvider().generate(DEFAULT_MODEL, body, _key())
        raw = str((data or {}).get("date") or "").strip()
        if _re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
            parsed = datetime.strptime(raw, "%Y-%m-%d").date()
            years = _re.findall(r"(?<!\d)(\d{4})(?!\d)", text)
            digits = {int(n) for n in _re.findall(r"\d+", text)}
            if (not years or str(parsed.year) in years) and parsed.day in digits:
                result = parsed
                print(f"[ai] 日期「{text}」内置格式认不出，AI 规整为 {parsed}", flush=True)
    except Exception as exc:
        print(f"[warn] AI 日期兜底失败：{type(exc).__name__}: {exc}", flush=True)
    _AI_DATE_CACHE[text] = result
    return result


def _match(query: str, records: list[ReferenceRecord], *, by_code: bool = False, by_vat: bool = False):
    if by_code:
        key = clean_text(query).casefold()
        hits = [record for record in records if clean_text(record.code).casefold() == key]
        if len(hits) == 1:
            return Match(query, "exact", hits[0].code, hits[0].name)
        return Match(query, "ambiguous" if hits else "unmatched")
    return match_exact(query, records, by_vat=by_vat)


def build_payload(
    *,
    company_id: int,
    company_name: str,
    config: CompanyConfig,
    references: ReferenceBundle | None,
    source_pdf: str | Path,
    source_sha256: str,
    header: dict[str, Any],
    items: list[dict[str, Any]],
    supplier_details: dict[str, str] | None = None,
    review: dict[str, Any] | None = None,
    export_identity: str = "",
    stock_group: str = "",
    import_file: str = "",
    supplier_override: str = "",
    purchase_override: str = "",
    cost_center_override: str = "",
    currency_override: str = "",
) -> ErpInvoicePayload:
    references = references or ReferenceBundle()
    invoice_date = parse_date(header.get("invoice_date"))
    # 票面另印的 supply_date 不采用：五个日期按 apply_dates 统一（2026-11-22 用户规则，见 entrydata._apply_dates）
    dates = apply_dates(invoice_date, config.period, config.target_month)

    supplier_name = clean_text(header.get("supplier_name"))
    supplier_vat = clean_text(header.get("supplier_vat") or header.get("supplier_vat_number"))
    supplier_match = _match(supplier_name, references.suppliers) if supplier_name else match_exact("", references.suppliers)
    if not supplier_match.matched and supplier_vat:
        supplier_match = _supplier_by_vat_and_name(supplier_vat, supplier_name, references.suppliers)
    if not supplier_match.matched and supplier_name:
        supplier_match = _supplier_by_tokens(supplier_name, references.suppliers)
    supplier_account = supplier_override or (supplier_match.code if supplier_match.matched else "")

    purchase_query = clean_text(header.get("purchase_account")) or clean_text(purchase_override)
    purchase_match = _match(purchase_query, references.purchase_accounts, by_code=True)
    if not purchase_match.matched and purchase_query:
        purchase_match = match_exact(purchase_query, references.purchase_accounts)
    purchase_account = purchase_override or (purchase_match.code if purchase_match.matched else clean_text(header.get("purchase_account")))

    cost_query = clean_text(header.get("cost_center")) or clean_text(cost_center_override)
    cost_match = _match(cost_query, references.cost_centers, by_code=True)
    if not cost_match.matched and cost_query:
        cost_match = match_exact(cost_query, references.cost_centers)
    if not cost_match.matched and cost_query:
        fallback = normalized_match(cost_query, references.cost_centers)
        if fallback:
            cost_match = fallback
    cost_center = cost_center_override or (cost_match.code if cost_match.matched else clean_text(header.get("cost_center")))

    lines: list[ErpLine] = []
    for index, item in enumerate(items, 1):
        code = clean_text(item.get("code") or item.get("item_code"))
        source = clean_text(item.get("code_source")) or ("printed" if code else "absent")
        description = clean_text(item.get("description") or item.get("english_description"))
        unit = clean_text(item.get("unit") or item.get("uom")) or infer_unit(description)
        group = (
            clean_text(item.get("stock_group"))
            or clean_text(stock_group)
            or infer_stock_group(description, code, unit)
        )
        lines.append(ErpLine(
            row=int(item.get("row") or index),
            description=description,
            code=code,
            code_source=source,
            unit=unit,
            quantity=_line_quantity(item),
            unit_price=_line_price(item),
            stock_group=group,
            uom=int(item.get("uom_number") or item.get("uom") or 1) if str(item.get("uom") or "").strip().isdigit() else 1,
        ))

    identity = export_identity or sha256(json.dumps(
        [company_id, source_sha256, header, items, config.period, config.target_month],
        ensure_ascii=False, sort_keys=True, default=str,
    ).encode()).hexdigest()
    if not purchase_account:
        fallback_code = default_purchase_account(references, lines)
        if fallback_code:
            purchase_account = fallback_code
            purchase_match = Match("Purchase of Materials", "exact", fallback_code, "Purchase of Materials")
    review_data = dict(review or {})
    matching = {
        "supplier": "manual" if supplier_override and not supplier_match.matched else supplier_match.status,
        "supplier_candidates": list(supplier_match.candidates),
        "purchase_account": "manual" if purchase_override and not purchase_match.matched else purchase_match.status,
        "cost_center": "manual" if cost_center_override and not cost_match.matched else cost_match.status,
    }
    return ErpInvoicePayload(
        company_id=company_id,
        company_name=company_name,
        source_pdf=str(source_pdf),
        source_sha256=source_sha256,
        export_identity=identity,
        supplier_name=supplier_name,
        supplier_account=supplier_account,
        supplier_vat=supplier_vat,
        invoice_no=clean_text(header.get("invoice_no") or header.get("supplier_invoice_no")),
        invoice_date=invoice_date,
        # 2026-11-22 用户规则：不跨月时五个日期统一用发票日期（不采用票面另印的供货日期），
        # 跨月（月报）时 Voucher / Supply 用申报月 1 号。apply_dates 已按此给出，直接用。
        # （上午 A11 改成「不跨月用票面供货日期」与此冲突，已撤回。）
        supply_date=dates.supply_date,
        voucher_date=dates.voucher_date,
        effective_date=dates.effective_date,
        due_date=dates.due_date,
        currency=clean_text(header.get("currency") or currency_override or DEFAULT_CURRENCY),
        amount_before_tax=decimal_text(header.get("amount_before_tax")) or decimal_text(0) or 0,
        vat_amount=decimal_text(header.get("vat_amount")) or decimal_text(0) or 0,
        invoice_total=decimal_text(header.get("invoice_total")) or decimal_text(0) or 0,
        purchase_account=purchase_account,
        cost_center=cost_center,
        lines=tuple(lines),
        import_file=import_file,
        financial_reviewed=bool(review_data.get("financial_reviewed")),
        review=review_data,
        matching=matching,
        supplier_details={k: clean_text(v) for k, v in (supplier_details or {}).items() if clean_text(v)},
    )


SUPPLIER_DETAIL_KEYS = (
    "account_head_name", "supplier_name_arabic", "supplier_name_en",
    "street_name", "additional_address", "building_number", "additional_number",
    "postal_code", "client_city", "province_state", "district_neighborhood",
    "other_id_type", "supplier_other_id", "country_code",
)

# 识别结果落的是票面字段名（city / district / other_id），台账要的是 ERP 字段名。
# 不映射的话城市、区域、Other ID 会在生成阶段被静默丢掉（实测 11 张票这三个字段全空）。
SUPPLIER_DETAIL_ALIASES = {
    "client_city": ("city",),
    "district_neighborhood": ("district", "neighborhood"),
    "supplier_other_id": ("other_id",),
}


def _supplier_details(supplier: dict[str, Any]) -> dict[str, str]:
    """从识别结果的 supplier_info 里取可用于建档/补齐的字段。"""
    details: dict[str, str] = {}
    for key in SUPPLIER_DETAIL_KEYS:
        value = clean_text(supplier.get(key))
        if not value:
            for alias in SUPPLIER_DETAIL_ALIASES.get(key, ()):
                value = clean_text(supplier.get(alias))
                if value:
                    break
        if value:
            details[key] = value
    for src, dst in (("supplier_name", "supplier_name"), ("supplier_vat_number", "supplier_vat")):
        value = clean_text(supplier.get(src))
        if value:
            details.setdefault(dst, value)
    # 英文名：优先用模型翻译的 supplier_name_en；只有它缺失时才退回原名
    # （退回原名意味着英文栏可能是阿语，建档日志会体现，便于事后发现）
    if details.get("supplier_name") and not details.get("supplier_name_en"):
        details["supplier_name_en"] = details["supplier_name"]

    # 沙特地址三个纯数字字段有硬性位数要求，位数不对 ERP 存不进去：
    # Building Number / Additional Number 必须 4 位，Postal Code 必须 5 位
    # （2026-11-21 用户现场确认：3 位、5 位的楼号都不采用，邮编写 4 位也存不了）。
    # 一律留空，不截断、不补零、不猜。
    for key, want_len in (("building_number", 4), ("additional_number", 4), ("postal_code", 5)):
        value = (details.get(key) or "").strip()
        if value and (not value.isdigit() or len(value) != want_len):
            details.pop(key, None)

    return details


def _truth_complete(truth: dict[str, Any] | None, document: dict[str, Any]) -> bool:
    if not truth or truth.get("confirmed") is not True or not clean_text(truth.get("reviewer")):
        return False
    fields = truth.get("fields") or {}
    items = truth.get("items") or []
    return bool(fields) and all(confirmation_valid(cell, document) for cell in fields.values()) and bool(items) and all(
        confirmation_valid(cell, document) for row in items for cell in row.values()
    )


def load_batch_invoice(
    *,
    index_path: str | Path,
    document_sha: str,
    company_id: int,
    company_name: str,
    config: CompanyConfig,
    references: ReferenceBundle | None = None,
    stock_group: str = "",
    supplier_override: str = "",
    purchase_override: str = "",
    cost_center_override: str = "",
    currency_override: str = "",
) -> dict[str, Any]:
    index_file = Path(index_path)
    index = json.loads(index_file.read_text(encoding="utf-8"))
    record = next((row for row in index.get("files", []) if row.get("sha256") == document_sha), None)
    if not record:
        raise ValueError(f"批次中找不到 PDF SHA-256：{document_sha}")
    result_path = Path(record.get("initial_result") or record.get("result") or "")
    if not result_path.is_file():
        raise FileNotFoundError(f"找不到提取结果：{result_path}")
    extraction = json.loads(result_path.read_text(encoding="utf-8"))
    model = extraction.get("original_model_output") or {}
    info = model.get("invoice_info") or {}
    supplier = model.get("supplier_info") or {}
    totals = model.get("totals") or {}
    accounting = model.get("accounting_suggestions") or {}
    excel = record.get("excel") or {}
    details = excel.get("details") or []
    if not details:
        details = [
            {
                "row": index + 1,
                "description": item.get("english_description", {}).get("value") if isinstance(item.get("english_description"), dict) else item.get("english_description"),
                "code": item.get("item_code", {}).get("value") if isinstance(item.get("item_code"), dict) else item.get("item_code"),
                "code_source": "printed" if (item.get("item_code") or {}).get("value") else "absent",
                "unit": item.get("unit", {}).get("value") if isinstance(item.get("unit"), dict) else item.get("unit"),
                "quantity": item.get("quantity", {}).get("value") if isinstance(item.get("quantity"), dict) else item.get("quantity"),
                "unit_price": item.get("unit_price", {}).get("value") if isinstance(item.get("unit_price"), dict) else item.get("unit_price"),
            }
            for index, item in enumerate((extraction.get("candidate") or {}).get("items") or [])
        ]
    truth_path = result_path.parent / "ground-truth.json"
    truth = None
    if truth_path.is_file():
        truth = audit_confirmations(json.loads(truth_path.read_text(encoding="utf-8")), extraction)
    reviewed = _truth_complete(truth, extraction)
    review = {
        "financial_reviewed": reviewed,
        "reviewer": clean_text((truth or {}).get("reviewer")),
        "confirmed_at": clean_text((truth or {}).get("confirmed_at")),
        "truth_path": str(truth_path) if truth_path.is_file() else "",
        "fields_confirmed": bool(truth and truth.get("confirmed")),
        "rows_confirmed": bool(truth and truth.get("items_confirmed")),
    }
    header = {
        "supplier_name": supplier.get("supplier_name"),
        "supplier_vat": supplier.get("supplier_vat_number"),
        "invoice_no": info.get("supplier_invoice_no"),
        "invoice_date": info.get("invoice_date"),
        "supply_date": info.get("supply_date"),
        "currency": model.get("currency") or currency_override,
        "amount_before_tax": totals.get("amount_before_tax"),
        "vat_amount": totals.get("vat_amount"),
        "invoice_total": totals.get("invoice_total"),
        "purchase_account": accounting.get("purchase_account") or purchase_override,
        "cost_center": record.get("cost_center") or cost_center_override,
    }
    payload = build_payload(
        company_id=company_id,
        company_name=company_name,
        config=config,
        references=references,
        source_pdf=record.get("source") or "",
        source_sha256=record.get("sha256") or document_sha,
        export_identity=excel.get("identity") or "",
        header=header,
        supplier_details=_supplier_details(supplier),
        items=details,
        review=review,
        stock_group=stock_group,
        supplier_override=supplier_override,
        purchase_override=purchase_override,
        cost_center_override=cost_center_override,
        currency_override=currency_override,
    )
    payload = replace(payload, import_file=str(excel.get("output") or ""))
    return {"payload": payload, "index": index, "record": record, "extraction": extraction, "truth": truth}

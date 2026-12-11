"""人工核对记录：预检问题的「确认无误」与票面字段「人工更正」（用户 2026-11-23 要求）。

用户原话归纳：预检报了「需人工确认」，但没有让人确认的功能——新用户核对后没问题该怎么答？
有问题又怎么纠正？这里把人的决定存下来，生成录入数据时自动套用：
  · 确认无误：当时列出的问题（按 code）降为「人工已确认」，不再阻止录入；之后出现的新问题照常拦。
  · 人工更正：票号 / 日期 / 供应商 VAT / 税前 / VAT / 含税，以人填的为准（人看过票面）。
按 PDF 内容 SHA 记，文件改名不影响；按公司分文件（paths.company_file）。
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

FILE_NAME = "manual-review.json"

# 人工可更正的票面字段：键 = 录入数据里的字段名，值 = 界面显示名
EDITABLE = {
    "invoice_no": "发票号",
    "invoice_date": "发票日期",
    "supplier_vat": "供应商 VAT",
    "amount_before_tax": "税前金额",
    "vat_amount": "VAT 税额",
    "invoice_total": "含税合计",
}


def review_path(company_name: str | None = None) -> Path:
    from ..paths import DATA_DIR, company_file, current_company_name
    return company_file(DATA_DIR / FILE_NAME, current_company_name(company_name))


def load(path: Path | str | None = None) -> dict:
    p = Path(path) if path else review_path()
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
    except (OSError, ValueError):
        return {}


def _save(data: dict, path: Path | str | None = None) -> None:
    from ..paths import atomic_write_text
    atomic_write_text(path or review_path(), json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True))


def get(sha: str, path: Path | str | None = None) -> dict:
    return dict(load(path).get(str(sha or "")) or {})


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def confirm(sha: str, invoice_no: str, codes: list[str], texts: list[str] | None = None,
            path: Path | str | None = None) -> dict:
    """「已核对票面，确认无误」：把当前这些问题标为人工已确认。"""
    if not sha:
        raise ValueError("缺少 PDF 指纹，无法记录确认")
    data = load(path)
    record = dict(data.get(sha) or {})
    confirmed = set(record.get("confirmed") or [])
    confirmed.update(c for c in codes if c)
    record.update(invoice_no=str(invoice_no or ""), confirmed=sorted(confirmed),
                  confirmed_texts=list(texts or [])[:20], confirmed_at=_now())
    data[sha] = record
    _save(data, path)
    return record


def correct(sha: str, invoice_no: str, fields: dict, path: Path | str | None = None) -> dict:
    """「修改票面信息」：只收 EDITABLE 里的字段；空值表示不改（撤销该字段的更正）。"""
    if not sha:
        raise ValueError("缺少 PDF 指纹，无法记录更正")
    data = load(path)
    record = dict(data.get(sha) or {})
    corrections = dict(record.get("corrections") or {})
    for key, value in (fields or {}).items():
        if key not in EDITABLE:
            continue
        text = str(value or "").strip()
        if text:
            corrections[key] = text
        else:
            corrections.pop(key, None)
    record.update(invoice_no=str(invoice_no or ""), corrections=corrections, corrected_at=_now())
    data[sha] = record
    _save(data, path)
    return record


def clear(sha: str, path: Path | str | None = None) -> None:
    """撤销这张票的全部人工记录（重新识别后，旧的确认不再适用）。"""
    data = load(path)
    if data.pop(str(sha or ""), None) is not None:
        _save(data, path)


def apply_corrections(payload: dict, record: dict) -> list[str]:
    """把人工更正写进识别 payload，返回改了哪些字段（显示名）。"""
    changed = []
    for key, value in (record.get("corrections") or {}).items():
        if key not in EDITABLE:
            continue
        if key == "supplier_vat":
            payload["supplier_vat"] = payload["supplier_vat_number"] = value
        else:
            payload[key] = value
        changed.append(EDITABLE[key])
    return changed


def downgrade_confirmed(issue_details: list[dict], record: dict) -> list[dict]:
    """确认过的问题降为 info「人工已确认」，不再阻止录入。"""
    confirmed = set(record.get("confirmed") or [])
    if not confirmed:
        return issue_details
    out = []
    for item in issue_details:
        if item.get("code") in confirmed and item.get("level") in ("warn", "error"):
            item = dict(item, level="info", text="人工已确认：" + str(item.get("text") or ""), confirmed=True)
        out.append(item)
    return out

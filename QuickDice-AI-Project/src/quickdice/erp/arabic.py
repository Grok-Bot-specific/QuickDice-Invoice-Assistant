"""供应商阿拉伯语字段补全。

沙特发票通常双语，但识别结果经常只落到英文/原文一侧；ERP 台账里的阿语框却
必须和阿语字段成对出现。等到录入现场再翻一个字段会卡住整条队列，所以在
**生成表格阶段**就把阿语备好，录入时直接粘贴。

原则（与 units.py 一致）：
1. 票面已有阿语 → 原样保留，不调模型；
2. 只有「英文有值、阿语为空」才翻译；
3. 常见城市/省/区先用内置词典，命中即用，不花模型调用；
4. 模型返回必须是阿拉伯字符，否则留空并记录缺口，绝不写乱码；
5. 任何失败都不阻断生成流程，只记 logs。
"""
from __future__ import annotations

import json
import re

from .ai_rules import RULES_CONTEXT

DEFAULT_MODEL = "deepseek-chat"
DEFAULT_PROFILE = "profile_6f7ac1823da81d2e"

# 英文字段 → 对应阿语字段（6 组，对应 Ledger Account 弹窗里的配对输入框）
PAIRS = [
    ("supplier_name_en", "supplier_name_arabic"),
    ("street_name", "street_name_arabic"),
    ("additional_address", "additional_address_arabic"),
    ("client_city", "client_city_arabic"),
    ("province_state", "province_arabic"),
    ("district_neighborhood", "neighborhood_arabic"),
]

# 常见城市/省/区，命中就不必调模型
CITY_DICT = {
    "riyadh": "الرياض", "al riyadh": "الرياض",
    "jeddah": "جدة", "jedda": "جدة",
    "dammam": "الدمام", "khobar": "الخبر", "al khobar": "الخبر",
    "dhahran": "الظهران", "jubail": "الجبيل", "yanbu": "ينبع",
    "makkah": "مكة المكرمة", "mecca": "مكة المكرمة",
    "madinah": "المدينة المنورة", "medina": "المدينة المنورة",
    "qassim": "القصيم", "buraydah": "بريدة", "unaizah": "عنيزة",
    "abha": "أبها", "tabuk": "تبوك", "hail": "حائل", "najran": "نجران",
    "jazan": "جازان", "hofuf": "الهفوف", "ahsa": "الأحساء",
}

PROVINCE_DICT = {
    "riyadh": "منطقة الرياض", "makkah": "منطقة مكة المكرمة",
    "madinah": "منطقة المدينة المنورة", "qassim": "منطقة القصيم",
    "eastern": "المنطقة الشرقية", "eastern province": "المنطقة الشرقية",
    "asir": "منطقة عسير", "tabuk": "منطقة تبوك", "hail": "منطقة حائل",
    "najran": "منطقة نجران", "jazan": "منطقة جازان",
}

SYSTEM = (
    RULES_CONTEXT
    + "\n任务：你是沙特商务阿拉伯语翻译。把给定的英文地址要素翻译成 ERP 台账要填的阿拉伯语。"
    "只输出阿拉伯字符，不要英文、不要解释。"
    '严格输出 JSON：{"items":[{"key":"client_city","ar":"الرياض"}]}'
)


def _has_arabic(text: str) -> bool:
    return bool(re.search(r"[\u0600-\u06FF]", text or ""))


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _dict_lookup(key: str, value: str) -> str:
    table = CITY_DICT if key == "client_city" else PROVINCE_DICT if key == "province_state" else {}
    return table.get(_norm(value), "")


def pending(details: dict) -> list[tuple[str, str, str]]:
    """列出需要补阿语的字段：(英文键, 阿语键, 英文值)。"""
    todo = []
    for en_key, ar_key in PAIRS:
        en_value = (details.get(en_key) or "").strip()
        ar_value = (details.get(ar_key) or "").strip()
        if en_value and not ar_value:
            todo.append((en_key, ar_key, en_value))
    return todo


def _key(company: str = "", profile: str = DEFAULT_PROFILE) -> str:
    from ..fast_batch import ProjectVault
    from ..paths import DATA_DIR, current_company_id
    key = ProjectVault(DATA_DIR).get(current_company_id(company), profile)
    if not key:
        raise RuntimeError("未取到 DeepSeek API Key")
    return key


def _translate(items: list[tuple[str, str, str]], model: str,
               company: str, profile: str) -> dict[str, str]:
    from ..vision.deepseek import DeepSeekProvider
    payload = [{"key": en_key, "en": value} for en_key, _ar, value in items]
    body = {
        "messages": [{"role": "system", "content": SYSTEM},
                     {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
        "response_format": {"type": "json_object"},
        "temperature": 0,
        "max_tokens": 600,
    }
    data, _meta = DeepSeekProvider().generate(model, body, _key(company, profile))
    result: dict[str, str] = {}
    for item in (data or {}).get("items") or []:
        key = str(item.get("key") or "").strip()
        value = str(item.get("ar") or "").strip()
        if key and _has_arabic(value):
            result[key] = value
    return result


def fill(details: dict, model: str = DEFAULT_MODEL,
         company: str = "", profile: str = DEFAULT_PROFILE) -> tuple[dict, list[str]]:
    """就地补全阿语字段，返回 (details, 仍缺的字段名)。

    缺的字段名用于在表格/抽屉里提示，不影响生成。
    """
    todo = pending(details)
    if not todo:
        return details, []

    # 先吃词典，剩下的才交给模型
    remain = []
    for en_key, ar_key, value in todo:
        hit = _dict_lookup(en_key, value)
        if hit:
            details[ar_key] = hit
        else:
            remain.append((en_key, ar_key, value))

    if remain:
        try:
            translated = _translate(remain, model, company, profile)
            for en_key, ar_key, _value in remain:
                if translated.get(en_key):
                    details[ar_key] = translated[en_key]
        except Exception as exc:
            print(f"阿语补全跳过（{type(exc).__name__}: {exc}）", flush=True)

    missing = [f"{en_key}（{(details.get(en_key) or '')[:18]}）" for en_key, ar_key, _ in todo
               if not (details.get(ar_key) or "").strip()]
    return details, missing

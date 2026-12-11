"""明细单位推断。

票面经常不写单位，或把单位塞进描述/规格列里（"50KG"、"5 LTR"、"20 PCS"），
导致录入表格的 UnitRateMethod 空白。这里在**生成表格阶段**让模型按商品描述判断单位。

原则：
1. 票面已明确给出单位时直接用，不调模型；
2. 只有缺失或单位明显是规格（如 "50KG" 其实是包装规格而不是计量单位）时才推断；
3. 模型返回的值必须落在允许清单里，否则保留空值待人工处理，绝不瞎猜。
"""
from __future__ import annotations

import json
import re

from .ai_rules import RULES_CONTEXT

ALLOWED = ["PCS", "CTN", "BOX", "SET", "BAG", "ROLL", "LTR", "ML", "KG", "TON",
           "DRUM", "GAL", "M", "M2", "M3", "PKT", "PAIR", "BTL", "SHEET", "LOT"]

DEFAULT_MODEL = "deepseek-chat"
DEFAULT_PROFILE = "profile_6f7ac1823da81d2e"   # 公司 2 已验证的 DeepSeek 凭据

SYSTEM = (
    RULES_CONTEXT
    + "\n任务：你是发票明细单位判定助手。给你若干商品行的描述、数量、单价与金额，"
    "判断每一行在采购发票里应当填写的计量单位。"
    "注意：描述里的 50KG、5L、10x20 之类往往是包装规格而不是计量单位；"
    "真正要填的是采购记账用的单位（如 CTN/ BAG/ PCS/ SET/ LTR/ KG）。"
    f"只能从这些里选：{', '.join(ALLOWED)}。"
    '严格输出 JSON：{"items":[{"row":1,"unit":"CTN","reason":"短语"}]}'
)


def _key(company: str = "", profile: str = DEFAULT_PROFILE) -> str:
    from ..fast_batch import ProjectVault
    from ..paths import DATA_DIR, current_company_id
    key = ProjectVault(DATA_DIR).get(current_company_id(company), profile)
    if not key:
        raise RuntimeError("未取到 DeepSeek API Key")
    return key


# 票面只印阿语单位时的对照（用户 2026-12-05：单位不能写成阿语，ERP 单位一律英文）。
# 键已做归一（去空格、ة→ه、أإآ→ا、ى→ي），见 _ar_key
_ARABIC_UNITS = {
    "حبه": "PCS", "حبات": "PCS", "قطعه": "PCS", "قطع": "PCS", "عدد": "PCS", "ع": "PCS", "وحده": "PCS",
    "كرتون": "CTN", "كرتونه": "CTN", "كراتين": "CTN",
    "علبه": "BOX", "صندوق": "BOX", "صناديق": "BOX",
    "طقم": "SET", "اطقم": "SET", "مجموعه": "SET",
    "كيس": "BAG", "اكياس": "BAG", "شوال": "BAG",
    "رول": "ROLL", "رولات": "ROLL", "لفه": "ROLL", "لفات": "ROLL",
    "لتر": "LTR", "ليتر": "LTR", "مل": "ML", "مليلتر": "ML",
    "كيلو": "KG", "كجم": "KG", "كغ": "KG", "كيلوغرام": "KG", "كيلوجرام": "KG",
    "طن": "TON", "برميل": "DRUM", "جالون": "GAL", "غالون": "GAL",
    "متر": "M", "م": "M", "مترمربع": "M2", "م2": "M2", "مترمكعب": "M3", "م3": "M3",
    "باكت": "PKT", "بكت": "PKT", "ربطه": "PKT", "زوج": "PAIR",
    "زجاجه": "BTL", "قاروره": "BTL", "لوح": "SHEET", "الواح": "SHEET", "ورقه": "SHEET",
    "مقطوعيه": "LOT", "مقطوع": "LOT", "خدمه": "LOT",
    "ساعه": "Hour", "ساعات": "Hour", "يوم": "Day", "ايام": "Day", "شهر": "Month", "اشهر": "Month",
    "رحله": "Trip", "نقله": "Trip", "ترب": "Trip",
}
_ARABIC = re.compile(r"[؀-ۿݐ-ݿﭐ-﷿ﹰ-﻿]")
_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")


def _ar_key(text: str) -> str:
    text = re.sub(r"\s+", "", str(text or "").translate(_ARABIC_DIGITS))
    for a, b in (("ة", "ه"), ("أ", "ا"), ("إ", "ا"), ("آ", "ا"), ("ى", "ي"), ("ـ", "")):
        text = text.replace(a, b)
    return re.sub(r"^ال", "", text) if len(text) > 3 else text


def english_unit(unit: str) -> str:
    """单位里有阿语：能对照就换成英文，对照不上返回空串（交给推断）；没有阿语原样返回。"""
    text = str(unit or "").strip()
    if not _ARABIC.search(text):
        return text
    latin = re.sub(r"[^A-Za-z0-9]", "", text)          # 「PCS / حبة」这种双写：留英文部分
    if latin and not latin.isdigit():
        return latin.upper() if latin.upper() in ALLOWED else latin
    return _ARABIC_UNITS.get(_ar_key(text), "")


def _clean(unit: str) -> str:
    text = re.sub(r"[^A-Z0-9]", "", (unit or "").upper())
    return text if text in ALLOWED else ""


def needs_inference(unit: str) -> bool:
    """票面单位为空、或者是明显规格写法（长度>5 或含数字）时才算需要推断。"""
    text = (unit or "").strip().upper()
    if not text:
        return True
    return bool(re.search(r"\d", text)) or len(text) > 5 or _clean(text) == ""


CHUNK = 20      # 每次最多问 20 行：一次问 59 行时 600 token 写不下，JSON 被截断、整张票推断失败（2026-11-22 推断）


def infer(lines: list[dict], model: str = DEFAULT_MODEL,
          company: str = "", profile: str = DEFAULT_PROFILE) -> list[str]:
    """给每行一个单位（与 lines 等长）；推断失败的行返回空串。多行时按 CHUNK 分批。"""
    if len(lines) > CHUNK:
        out: list[str] = []
        for start in range(0, len(lines), CHUNK):
            out.extend(_infer_chunk(lines[start:start + CHUNK], model, company, profile))
        return out
    return _infer_chunk(lines, model, company, profile)


def _infer_chunk(lines: list[dict], model: str, company: str, profile: str) -> list[str]:
    payload = []
    for index, line in enumerate(lines, 1):
        payload.append({
            "row": index,
            "description": (line.get("description") or "")[:180],
            "quantity": line.get("quantity"),
            "unit_price": line.get("unit_price"),
            "printed_unit": line.get("unit") or "",
        })
    from ..vision.deepseek import DeepSeekProvider
    body = {
        "messages": [{"role": "system", "content": SYSTEM},
                     {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
        "response_format": {"type": "json_object"},
        "temperature": 0,
        # 每行约 30~40 token（row + unit + reason），按行数放大，免得 JSON 被截断
        "max_tokens": min(4000, 120 + 45 * len(lines)),
    }
    data, _meta = DeepSeekProvider().generate(model, body, _key(company, profile))
    items = (data or {}).get("items") or []
    result = ["" for _ in lines]
    for item in items:
        try:
            row = int(item.get("row"))
        except (TypeError, ValueError):
            continue
        if 1 <= row <= len(result):
            result[row - 1] = _clean(item.get("unit", ""))
    return result


def _infer_gemini(lines: list[dict], company: str = "") -> list[str]:
    """DeepSeek 用不了时换 Gemini 问同一个问题。"""
    from ..fast_batch import ProjectVault
    from ..paths import DATA_DIR, current_company_id
    from ..vision.gemini import GeminiProvider
    key = ProjectVault(DATA_DIR).get(current_company_id(company), "gemini")
    if not key:
        return ["" for _ in lines]
    rows = [{"row": i, "description": (x.get("description") or "")[:180], "quantity": x.get("quantity"),
             "unit_price": x.get("unit_price")} for i, x in enumerate(lines, 1)]
    body = {"contents": [{"role": "user", "parts": [{"text": SYSTEM + "\n" + json.dumps(rows, ensure_ascii=False)}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0}}
    data, _meta = GeminiProvider().generate("gemini-2.5-flash", body, key)
    result = ["" for _ in lines]
    for item in (data or {}).get("items") or []:
        row = str(item.get("row") or "")
        if row.isdigit() and 1 <= int(row) <= len(result):
            result[int(row) - 1] = _clean(item.get("unit", ""))
    return result


_SERVICE = re.compile(r"RENT|SERVICE|TRANSPORT|DELIVERY|INSTALL|MAINTENANCE|CHARGE|\bFEES?\b", re.I)


def default_unit(description: str) -> str:
    """模型都问不出来时的保底单位，绝不留空（2026-12-04 用户要求）：服务、租赁类按 LOT，其余按 PCS。"""
    return "LOT" if _SERVICE.search(str(description or "")) else "PCS"


def infer_always(lines: list[dict], **kw) -> list[tuple[str, str]]:
    """每行一定给出 (单位, 来源)：DeepSeek → Gemini → 保底规则。"""
    units = ["" for _ in lines]
    for ask in (lambda x: infer(x, **kw), lambda x: _infer_gemini(x, kw.get("company", ""))):
        left = [i for i, u in enumerate(units) if not u]
        if not left:
            break
        try:
            for i, unit in zip(left, ask([lines[i] for i in left])):
                units[i] = unit
        except Exception:  # noqa: BLE001 - 余额不足、过载、超时都换下一个办法
            continue
    return [(u, "inferred") if u else (default_unit(x.get("description")), "default") for u, x in zip(units, lines)]


# ---- 单位登记表（用户 2026-11-23）----
# 每次出现过的单位都登记：票面印的（printed）和模型推断的（inferred）。下次同样的明细直接查表，
# 不再花时间推断，也保证全公司同一种东西用同一个单位。票面印的优先，会覆盖之前推断的。
REGISTER_NAME = "unit-register.json"


def register_path(company_name: str | None = None):
    from ..paths import DATA_DIR, company_file, current_company_name
    return company_file(DATA_DIR / REGISTER_NAME, current_company_name(company_name))


def description_key(text: str) -> str:
    """登记表的键：英文描述大写、只留字母数字、空白合并。数字保留（50KG 和 25KG 可能单位不同）。"""
    return " ".join(re.sub(r"[^A-Z0-9]+", " ", str(text or "").upper()).split())


def load_register(path=None) -> dict:
    from pathlib import Path
    p = Path(path) if path else register_path()
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
    except (OSError, ValueError):
        return {}


def save_register(data: dict, path=None) -> None:
    from ..paths import atomic_write_text
    atomic_write_text(path or register_path(), json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True))


def _remember(register: dict, line: dict, unit: str, source: str, invoice: str = "") -> bool:
    key = description_key(line.get("description"))
    if not key or not unit:
        return False
    old = register.get(key)
    if old and old.get("unit") == unit:
        old["count"] = int(old.get("count") or 0) + 1
        if source == "printed":
            old["source"] = "printed"
        return True
    if old and old.get("source") == "printed" and source != "printed":
        return False                       # 票面印过的不被推断值覆盖
    register[key] = {"unit": unit, "source": source, "count": 1,
                     "example": str(line.get("description") or "")[:120], "first_invoice": invoice,
                     **({"replaced": old.get("unit")} if old else {})}
    return True


def fill(lines: list[dict], model: str = DEFAULT_MODEL,
         company: str = "", profile: str = DEFAULT_PROFILE,
         register_file=None, invoice: str = "") -> list[int]:
    """就地补齐 lines 的 unit 字段，返回由模型判定的行号列表（1 基）。

    顺序：票面有单位 → 登记；票面没有 → 先查登记表；查不到才问模型，模型结果也登记。
    登记表写失败不影响生成（只是下次还得推断）。
    """
    register = load_register(register_file)
    dirty = False
    for line in lines:
        # 阿语单位先换成英文；对照不上的清空交给推断，绝不把阿语写进 ERP（用户 2026-12-05）
        if _ARABIC.search(str(line.get("unit") or "")):
            line["unit"] = english_unit(line.get("unit"))
    for line in lines:
        if not needs_inference(line.get("unit")):
            dirty |= _remember(register, line, _clean(line.get("unit")), "printed", invoice)
    targets = []
    for index, line in enumerate(lines):
        if not needs_inference(line.get("unit")):
            continue
        hit = register.get(description_key(line.get("description")))
        if hit and _clean(hit.get("unit")):
            line["unit"] = _clean(hit["unit"])
            line["unit_source"] = "register"
        else:
            targets.append(index)
    changed = []
    if targets:
        units = infer_always([lines[i] for i in targets], model=model, company=company, profile=profile)
        for index, (guess, source) in zip(targets, units):
            # 票面印了单位但不在常用清单（如 Hour、TRUCK），模型也没给出更好的：保留票面写法
            # 阿语写法不保留（模型都挂了时原来会把「حبة」原样写进 ERP，2026-12-05 排查）
            printed = str(lines[index].get("unit") or "").strip()
            if source == "default" and printed and not _ARABIC.search(printed):
                continue
            lines[index]["unit"] = guess
            lines[index]["unit_source"] = source
            changed.append(index + 1)
            if source == "inferred":  # 保底值不登记，免得以后一直沿用
                dirty |= _remember(register, lines[index], guess, "inferred", invoice)
    if dirty:
        try:
            save_register(register, register_file)
        except Exception:
            pass
    return changed

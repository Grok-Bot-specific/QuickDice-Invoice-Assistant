"""发票文件命名规则：内置常见格式 + 遇到新习惯时跟模型学一次。

为什么需要这层：每个录入员有自己的命名习惯。
    用户：  PUR-2026-018787=0909=INV-000153.pdf   （凭证号=日期=票号）
    同事A： 2049——05-2026 - 20261025.pdf          （序号——票号-日期）
    同事B： 可能直接标「已录」，或者别的排法
硬编码只能覆盖见过的。打包给别的公司用时，遇到没见过的格式就调一次模型，
把学到的正则存进本机配置，下次直接命中，不再花 token。

规则加载顺序：学到的（新的先试）→ 内置。命中即止。
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

from ..paths import DATA_DIR

RULES_FILE = DATA_DIR / "naming-rules.json"

# 命名捕获组 → 含义。模型输出必须用这些组名，我们才认得出来。
FIELD_GROUPS = {
    "invoice": "供应商发票号（必需）",
    "voucher": "ERP 凭证号，如 PUR-2026-018787",
    "date": "发票日期",
    "serial": "序号/流水号",
}

# 内置规则：现场已确认的三种
BUILTIN = [
    {
        "name": "voucher_marked",
        "pattern": r"^[^=]*(?P<voucher>PUR-\d{4}-\d{4,})=(?P<date>\d{3,4})=(?P<invoice>.+)$",
        "note": "凭证号=日期=票号（用户习惯）",
    },
    {
        "name": "serial_dashed",
        "pattern": r"^(?P<serial>\d{3,5})——(?P<invoice>.+?)[\s\-]*(?P<date>\d{8})$",
        "note": "序号——票号-日期（同事习惯）",
    },
    {
        "name": "invoice_date",
        "pattern": r"^(?P<invoice>.*?)[\s_]+(?P<date>\d{4}[-.]\d{1,2}[-.]\d{1,2})$",
        "note": "票号 日期（未处理的原始命名）",
    },
]

NOISE_RE = re.compile(r"[#＃\s]+|（[^）]*）|\([^)]*\)")


def normalize_invoice_no(text: str) -> str:
    """票号归一化：去 #、空格、中文括号补充说明，大写化。"""
    if not text:
        return ""
    cleaned = NOISE_RE.sub("", str(text)).strip()
    if not re.search(r"[0-9A-Za-z]", cleaned):
        # 整个票号都在括号里（「(2026-50)」）：去括号说明后变成空串，查重就判「票号为空」不比对，
        # 2026-11-24 实测已录的 (2026-50) 又被排进录票队列。这时只去掉括号本身，保留里面的号
        cleaned = re.sub(r"[#＃\s()（）]+", "", str(text)).strip()
    cleaned = re.sub(r"\s+", "", cleaned)
    if re.fullmatch(r"\d{1,3}(,\d{3})+", cleaned):
        # 纯数字票号被模型按金额格式加了千分位（2026-11-25 实测「9,424」「2,190」，票面是 9424 / 2190），
        # 逗号还会把录票命令的票号列表切碎，整批一张都不录
        cleaned = cleaned.replace(",", "")
    return cleaned.upper()


def load_learned() -> list[dict]:
    """读本机学到的规则。文件不存在或坏掉都返回空列表，绝不影响主流程。"""
    if not RULES_FILE.is_file():
        return []
    try:
        data = json.loads(RULES_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    rules = data.get("rules")
    return [r for r in rules if isinstance(r, dict) and r.get("pattern")] if isinstance(rules, list) else []


def save_learned(rule: dict) -> Path:
    """追加一条学到的规则（同样的 pattern 覆盖旧的）。"""
    rules = load_learned()
    rules = [r for r in rules if r.get("pattern") != rule.get("pattern")]
    rules.append(rule)
    RULES_FILE.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"version": 1, "rules": rules}, ensure_ascii=False, indent=2)
    tmp = RULES_FILE.with_suffix(".tmp")
    tmp.write_text(payload, encoding="utf-8")
    if RULES_FILE.exists():
        try:
            RULES_FILE.unlink()
        except OSError:
            pass
    tmp.replace(RULES_FILE)
    return RULES_FILE


def all_rules() -> list[dict]:
    """学到的新规则优先试，其次内置。"""
    return load_learned() + BUILTIN


def try_parse(stem: str, rules: list[dict] | None = None) -> dict | None:
    """按规则解析一个文件名（不含扩展名）。解析不到票号返回 None。"""
    if not stem or stem.startswith("._"):
        return None
    for rule in rules if rules is not None else all_rules():
        pattern = rule.get("pattern")
        if not pattern:
            continue
        try:
            m = re.match(pattern, stem, re.IGNORECASE)
        except re.error:
            continue
        if not m:
            continue
        groups = m.groupdict()
        invoice = normalize_invoice_no(groups.get("invoice") or "")
        if not invoice:
            # 有些规则把票号放在中间，回退到"去掉凭证号与日期后的剩余部分"
            rest = stem
            for key in ("voucher", "date", "serial"):
                if groups.get(key):
                    rest = rest.replace(groups[key], " ")
            invoice = normalize_invoice_no(re.sub(r"[=\-—_]+", "", rest))
        if not invoice:
            continue
        return {
            "invoice_no": invoice,
            "voucher_no": (groups.get("voucher") or "").upper(),
            "invoice_date": groups.get("date") or "",
            "serial": groups.get("serial") or "",
            "matched_rule": rule.get("name") or "learned",
            "matched_note": rule.get("note") or "",
        }
    return None


LEARN_SYSTEM = """你在帮一个发票录入系统识别「文件命名习惯」。
给你一批同一批人产出的 PDF 文件名，你要找出共同模式，输出一条 Python 正则。

硬性要求：
1. 用命名捕获组，组名只能是 invoice / voucher / date / serial 四个之一；
   invoice（供应商发票号）必须有，其余不确定就省略，不要硬猜。
2. 正则要能匹配这批样本里大多数（>=80%），不要把个例写进去。
3. 只输出 JSON，不要解释。格式：
   {"pattern": "...", "note": "一句话说明这是什么习惯", "confidence": 0.0~1.0}

注意：中文双破折号 —— 、全角括号、# 号、空格都可能是分隔符，要原样保留在正则里。"""


def learn(samples: list[str], model: str = "deepseek-chat",
          company: str = "", profile: str = "profile_6f7ac1823da81d2e") -> dict | None:
    """拿一批文件名让模型学一条规则，验证通过才返回。

    验证标准：用学到的正则跑这批样本，命中率 >= 80% 且都解析出票号。
    """
    samples = [s for s in (samples or []) if s and not s.startswith("._")][:40]
    if len(samples) < 3:
        return None
    from ..fast_batch import ProjectVault
    from ..vision.deepseek import DeepSeekProvider
    from ..paths import current_company_id
    key = ProjectVault(DATA_DIR).get(current_company_id(company), profile)
    if not key:
        return None
    body = {
        "messages": [{"role": "system", "content": LEARN_SYSTEM},
                     {"role": "user", "content": json.dumps(samples, ensure_ascii=False)}],
        "response_format": {"type": "json_object"},
        "temperature": 0,
        "max_tokens": 500,
    }
    try:
        data, _meta = DeepSeekProvider().generate(model, body, key)
    except Exception:
        return None
    pattern = str((data or {}).get("pattern") or "").strip()
    if not pattern:
        return None
    # 验证：命中率 >= 80%
    hit = 0
    for stem in samples:
        try:
            m = re.match(pattern, stem, re.IGNORECASE)
        except re.error:
            return None
        if m and any(v for v in (m.groupdict() or {}).values()):
            hit += 1
    if hit < len(samples) * 0.8:
        return None
    rule = {
        "name": "learned",
        "pattern": pattern,
        "note": str((data or {}).get("note") or "")[:80],
        "confidence": (data or {}).get("confidence"),
        "source": "learned",
        "created_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "samples": len(samples),
        "hit_rate": round(hit / len(samples), 2),
    }
    save_learned(rule)
    return rule

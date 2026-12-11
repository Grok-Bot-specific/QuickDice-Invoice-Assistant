"""把预检报告汇总成 ERP 录入数据（entry 数据）。

GUI 的「ERP 录入」页与 ``scripts/erp_entry.py`` 共用这一份 JSON：
    预检报告 <OUTPUT_DIR>/preflight/PREFLIGHT-*.json
      → ERP-ENTRY-DATA.json（{发票号: {表头字段, lines[]}}）

字段契约以 ``erp_entry.enter()`` 实际读取的键为准，改动前先确认那边。
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

# 路径统一走 paths.py（R-37 / A6），换目录或换机器只改环境变量
from ..paths import DATA_DIR, EXTRACTION_DIR, OUTPUT_DIR, current_company_vat

DEFAULT_PREFLIGHT_DIR = OUTPUT_DIR / "preflight"
DEFAULT_OUT = OUTPUT_DIR / "ERP-ENTRY-DATA.json"


_ASCII_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫٬", "01234567890123456789.,")


def ascii_digits(value) -> str:
    """阿拉伯数字 / 波斯数字 / 阿语小数点和千分位 → 普通写法（ERP 的数字和编码框只认普通数字）。"""
    return str(value if value is not None else "").translate(_ASCII_DIGITS)


def _dec(value) -> Decimal | None:
    if value is None:
        return None
    # 票面会把货币单位写进数字（'550.00 SR'、'1.30 SAR'），不清掉 Decimal 解析失败，
    # 原始文本就会原样进 Excel，ERP 报「不能在 UnitPrice 列中存储 <550.00 SR>」
    # （2026-11-21 实测 3 行）。只留数字、小数点和正负号。
    # 阿拉伯数字（٠١٢…）与阿语小数点「٫」先换成普通写法：原来「12٫5」里的 ٫ 被当杂字删掉，变成 125（2026-12-05 排查）
    text = re.sub(r"[^\d.\-+]", "", ascii_digits(value).replace(",", ""))
    if not text:
        return None
    try:
        return Decimal(text)
    except Exception:
        return None


def _fmt(value: Decimal) -> str:
    """单价写成字符串，保留必要精度（最多 6 位，去掉尾随 0）。"""
    text = f"{value:.6f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


ERP_PRICE_PLACES = 4   # R-125：ERP 单价只存 4 位小数（2026-12-08 票 70 实测：6 位单价录进去合计少 0.18，按 4 位反算正好对上）


def _fit_residual(priced: list[tuple[Decimal, Decimal]], target: Decimal, quantum: Decimal) -> list[tuple[Decimal, Decimal]]:
    """单价只能按 quantum（0.0001）变动时，在一两行上加减若干步，让 Σ qty×price 落到 target 半分以内。

    比例分摊后四舍五入到 4 位会留下几分钱残差；最后一行吸收不了（7332.5 × 0.0001 = 0.73 一步）。
    先试单行，再试两行组合（每行最多 ±300 步）。找不到就返回原样（由调用方照常提示）。
    """
    half_cent = Decimal("0.005")
    current = sum((q * p for q, p in priced), Decimal(0))
    rest = target - current
    if abs(rest) <= half_cent:
        return priced
    steps = [q * quantum for q, _p in priced]
    for i, step in enumerate(steps):
        k = (rest / step).to_integral_value(rounding=ROUND_HALF_UP)
        if abs(rest - k * step) <= half_cent and priced[i][1] + k * quantum > 0:
            out = list(priced)
            out[i] = (priced[i][0], priced[i][1] + k * quantum)
            return out
    for i, si in enumerate(steps):
        for ki in range(-300, 301):
            left = rest - ki * si
            for j, sj in enumerate(steps):
                if j == i:
                    continue
                kj = (left / sj).to_integral_value(rounding=ROUND_HALF_UP)
                if abs(left - kj * sj) <= half_cent and priced[i][1] + ki * quantum > 0 and priced[j][1] + kj * quantum > 0:
                    out = list(priced)
                    out[i] = (priced[i][0], priced[i][1] + ki * quantum)
                    out[j] = (priced[j][0], priced[j][1] + kj * quantum)
                    return out
    return priced


def reconcile_amounts(lines: list[dict], net_total, max_places: int = ERP_PRICE_PLACES,
                      adjust_large: bool = True) -> tuple[list[dict], str]:
    """明细合计与票面税前金额不闭合时，按单价小数位反算。

    票面金额是权威值。qty×unit_price 的合计差在 1 分以内视为已闭合；
    否则把单价精度放大到最多 6 位、按金额比例分摊，最后一行吸收残差，保证合计精确落回票面金额。
    用户 2026-11-23 规定：**无论如何认准票面总金额**（税前 / VAT / 含税），明细对不上就微调明细。
    原来差额超过 1.00 或 0.1% 就不调、报问题；现在照样调，说明里带「差额较大」，由 build 提示核对是否漏行。
    返回 (lines, 说明)；没动过时说明为空串。
    """
    target = _dec(net_total)
    if target is None or target <= 0 or not lines:
        return lines, ""
    priced: list[tuple[Decimal, Decimal]] = []
    for line in lines:
        qty = _dec(line.get("quantity"))
        price = _dec(line.get("unit_price"))
        if qty is None or price is None or qty <= 0:
            return lines, ""
        priced.append((qty, price))
    current = sum((qty * price for qty, price in priced), Decimal(0))
    diff = target - current
    # 半分以内才算闭合：差满 1 分钱就要反算，否则凭证合计与票面对不上
    if abs(diff) <= Decimal("0.005"):
        return lines, ""
    tolerance = max(Decimal("1.00"), target * Decimal("0.001"))
    large = abs(diff) > tolerance
    if current <= 0:
        return lines, ""
    if large and not adjust_large:
        # R-115（用户 2026-12-07）：录票阶段只保证明细和票面一致，票面合计放到检查 / 发布环节。
        # 差额大又说不出原因（没有扣减行、不是折扣票）时不再改单价，明细按票面原样录
        return lines, (f"明细合计与票面税前不符：明细 {current} / 票面税前 {target}（差 {diff}），"
                       f"明细按识别原样录入，合计留给检查 / 发布环节核对")

    quantum = Decimal(1).scaleb(-max_places)
    ratio = target / current
    new_lines = [dict(line) for line in lines]
    # R-125：每行单价都按 ERP 能存的位数取整（原来最后一行用「残差 / 数量」得出无限位小数，ERP 截掉后合计差几分），
    # 再在一两行上按最小步长补齐残差
    adjusted = [(qty, (price * ratio).quantize(quantum, rounding=ROUND_HALF_UP)) for qty, price in priced]
    adjusted = _fit_residual(adjusted, target, quantum)
    for index, (_qty, new_price) in enumerate(adjusted):
        new_lines[index]["unit_price"] = _fmt(new_price)
    if large:
        return new_lines, (f"差额较大：明细合计 {current} 与票面税前 {target} 差 {diff}，"
                           f"已按票面金额微调各行单价，请核对是否漏行或读错数量")
    return new_lines, f"明细合计 {current} → 票面 {target}，单价精度放大到 {max_places} 位"


_DEDUCTION_WORDS = re.compile(r"DEDUCT|DISCOUNT|RETENTION|\bLESS\b|ADVANCE|REBATE|PENALT|خصم", re.I)


def drop_deduction_lines(lines: list[dict]) -> tuple[list[dict], list[str]]:
    """扣减 / 负数行不录（用户 2026-11-23 规定：不录扣减行，金额摊到其他行）。

    判定：数量 ≤0、单价 <0，或单价为 0 且描述是扣减 / 折扣类（DEDUCTION FOR PPE 被识别成 0×0）。
    去掉后由 reconcile_amounts 按票面税前把差额摊到其余各行（R-62）。只剩扣减行时不动（交给预检报错）。
    返回 (保留的行, 被去掉行的描述)。
    """
    kept, dropped = [], []
    for line in lines:
        qty, price = _dec(line.get("quantity")), _dec(line.get("unit_price"))
        desc = str(line.get("description") or "")
        is_deduction = ((qty is not None and qty <= 0) or (price is not None and price < 0)
                        or ((price is None or price == 0) and bool(_DEDUCTION_WORDS.search(desc))))
        (dropped if is_deduction else kept).append(line if not is_deduction else desc[:60])
    if not kept:
        return lines, []
    return kept, dropped


KNOWN_GROUPS = {"Goods", "Services", "Rental Services", "Technical Services",
                "Project Support Services", "Equipments Spare Parts", "Goods2", "Material"}


def _stock_group(line: dict, payload: dict) -> str:
    """明细行的 Stock Group。

    extraction 的 items 里没有这个字段，只有顶层 stock_group_suggestion，
    而且模型常常给 null 或自由文本（Food Products）。留空会让录入时
    GROUPS.index("") 抛 ValueError: '' is not in list，整票直接失败
    （2026-11-20 实测第 1 张就崩）。
    Goods 在 ERP 上传无响应，erp_entry 的 GROUP_ALIAS 会换成 Material，兜底安全。
    """
    value = (line.get("stock_group") or "").strip()
    if value:
        return value
    # 服务类必须先认出来：租赁（RNTL）和工程服务（PROJ）的 Code 进不了 Material 组，
    # 上传 60 秒无响应、整票失败（2026-11-22 实测 2026-00540 / TIC-2026-00029 / 2079363R）。
    code = str(line.get("code") or "").strip().upper()
    unit = str(line.get("unit") or "").strip().lower()
    if code.startswith("RNTL"):
        return "Rental Services"
    if code.startswith("PROJ") or unit in ("hour", "hours", "day", "days", "month", "months", "ton", "ton/day"):
        return "Services"
    suggestion = str(payload.get("stock_group_suggestion") or "").strip()
    if suggestion in KNOWN_GROUPS:
        return suggestion
    text = suggestion.casefold()
    if "spare" in text or "part" in text:
        return "Equipments Spare Parts"
    return "Goods"


def _squash(value: object) -> str:
    """去掉一切非字母数字并小写：DURMA PP12 / DURMA PP 12 这类空格差异要能匹配上。"""
    return "".join(ch for ch in str(value or "").casefold() if ch.isalnum())


# 明细所属 Stock Group → Purchase-Accounts 台账里的科目名。
# 2026-11-20 用户明确：不能固定 L00297，也不能只认「Purchase of Materials」，
# 要结合发票明细（货物 / 租赁 / 服务）到台账里选。表里只放台账真实存在的科目名。
GROUP_ACCOUNTS = {
    "Goods": "purchase of materials",
    "Goods2": "purchase of materials",
    "Material": "purchase of materials",
    "Equipments Spare Parts": "purchase of materials",
    "Rental Services": "hiring of equipment rental services",
    "Services": "hiring of support services",
    "Project Support Services": "hiring of support services",
    "Technical Services": "hiring of support services",
}


def _pick_purchase_account(records: list, lines: list[dict] | None = None) -> str:
    """按明细的 Stock Group 到 Purchase-Accounts 台账里找对应科目。

    没有明细组信息时才退回「Purchase of Materials」。
    找不到对应科目返回空串，由预检报问题，不硬塞一个科目。
    """
    if not records:
        return ""
    groups = {str((line or {}).get("stock_group") or "").strip() for line in (lines or [])}
    groups.discard("")
    wanted = [GROUP_ACCOUNTS[group] for group in sorted(groups) if group in GROUP_ACCOUNTS]
    if not wanted:
        wanted = ["purchase of materials"]
    for keyword in wanted:
        for record in records:
            if keyword in str(record.name or "").casefold():
                return record.code
    return ""


def _apply_dates(payload: dict, period: str | None, target_month: str | None) -> dict:
    """按申报周期算五个日期。

    用户 2026-11-20 确认、2026-11-22 重申的规则（HARD-RULES R-52）：
    · 月报，且发票月份 ≠ 目标月：Voucher Date 和 Supply Date 定为目标月 01 日，
      Invoice / Effective / Due Date 按票面发票日期；
    · 发票月份 = 目标月（或非月报）：五个日期全部等于票面发票日期，
      不采用票面另印的供货日期（不能出现一个 13 号、一个 15 号）。
    """
    raw_invoice = payload.get("invoice_date")
    if not raw_invoice:
        return {}
    try:
        from .payload import parse_date
        invoice = parse_date(raw_invoice)
    except Exception:
        return {}
    # 2026-11-22 用户重申：不跨月时五个日期必须统一用发票日期，不能一个 13 号一个 15 号；
    # 票面另印的 Supply Date 不再采用（原来按票面供货日期填，会出现两个不同日期）。
    supply = invoice

    target = None
    if period and target_month:
        try:
            from datetime import date as _date
            target = _date.fromisoformat(f"{target_month}-01")
        except Exception:
            target = None

    if target and str(period) == "月报" and (invoice.year, invoice.month) != (target.year, target.month):
        voucher_date = target
        supply = target
    else:
        voucher_date = invoice
    return {
        "voucher_date": voucher_date.isoformat(),
        "supply_date": supply.isoformat(),
        "effective_date": invoice.isoformat(),
        "due_date": invoice.isoformat(),
    }


def _normalize_groups(lines: list[dict], rules: list[dict] | None) -> list[dict]:
    """按「发票编码规则」把禁用分组换成用户配置的替代分组。

    启用分组保持发票实际推断结果，不做任何替换。
    """
    table: dict[str, tuple[bool, str]] = {}
    for rule in rules or []:
        name = str((rule or {}).get("name") or "").strip()
        if not name:
            continue
        table[name.casefold()] = (bool(rule.get("enabled")), str(rule.get("replacement") or "").strip())
    for line in lines:
        group = str(line.get("stock_group") or "").strip()
        if not group:
            continue
        enabled, replacement = table.get(group.casefold(), (True, ""))
        if not enabled and replacement:
            line["stock_group"] = replacement
    return lines


CODE_STATE = DATA_DIR / "gs-code-state.json"


def _rule_edited_by_user(start: str, record: dict | None) -> bool:
    """发票编码规则的起始编号是不是用户手改过（用户 2026-11-23：一切以发票编码规则为准）。

    应用自己留下的值只有两种：上次发号时的规则起点（record["start"]），或发完号回写的「下一个」
    （前缀 + record["next"]）。规则里是别的值 = 用户改过 → 以规则为准，不再取「历史最高」去覆盖它。
    没有发号记录时规则本来就是唯一来源，不算改过。
    """
    if not record:
        return False
    match = re.fullmatch(r"(.*?)(\d+)$", str(start or "").strip())
    if not match:
        return False
    prefix, digits = match.group(1), match.group(2)
    known = {str(record.get("start") or "").strip()}
    try:
        known.add(f"{prefix}{int(record.get('next')):0{len(digits)}d}")
    except (TypeError, ValueError):
        pass
    return str(start).strip() not in known


def thousands_artifact(number, source_pdf) -> bool:
    """票号「9,424」是不是模型加的千分位：纯数字千分位写法，且源文件名开头就是去掉逗号的数字（R-72）。"""
    text = str(number or "").strip()
    if not re.fullmatch(r"\d{1,3}(,\d{3})+", text):
        return False
    plain = text.replace(",", "")
    stem = Path(str(source_pdf or "")).stem
    return bool(re.match(re.escape(plain) + r"(?!\d)", stem))


def _assign_codes(lines: list[dict], rules: list[dict] | None,
                  state_path: Path | str = CODE_STATE,
                  company_id: int | str | None = None,
                  reuse: list[str] | None = None,
                  invoice: str = "") -> list[dict]:
    """票面 Code 为空时，按禁用分组的「GSCode 起始编号」连续发号。

    规则（用户 2026-11-20 确认）：
      · 启用分组：不补号，按发票实际情况；
      · 禁用分组：用替代分组录票，Code 空的按起始编号连续发号；
      · 发号状态按分组持久化，只增不回收，重启/重试不会重号。

    reuse：上一次生成时这张票已分配过的 Code（按行）。存在就直接复用，
    否则每点一次「生成数据」都会白吃一批编号（2026-11-21 实测：04427 → 04435）。
    """
    table: dict[str, dict] = {}
    for rule in rules or []:
        name = str((rule or {}).get("name") or "").strip()
        if name:
            table[name.casefold()] = rule
    state: dict = {}
    p = Path(state_path)
    if p.is_file():
        try:
            state = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            state = {}
    registry = load_code_registry(company_id, p)
    changed = False
    # 用户 2026-11-23：一切以发票编码规则为准。规则起始编号被用户手改过 → 发号计数从规则起点重新数，
    # 并记下 floor：之后沿用旧号时，低于 floor 的一律不沿用（可能已被用户手工录票用掉）。
    for name0, rule0 in ((str(r.get("name") or "").strip(), r) for r in rules or []):
        start0 = str(rule0.get("start_code") or "").strip()
        m_start = re.fullmatch(r"(.*?)(\d+)$", start0)
        if not name0 or rule0.get("enabled") or not m_start:
            continue
        key0 = f"{company_id}:{name0}" if company_id not in (None, "") else name0
        if _rule_edited_by_user(start0, state.get(key0)):
            state[key0] = {"start": start0, "next": int(m_start.group(2)), "floor": int(m_start.group(2))}
            changed = True
    # （R-80 已撤销，用户 2026-11-25 更正：同 Code 不同描述的票上传全空是网络不稳定 / 断连造成的，
    #  票面 Code 照用；上传后明细空白由录入侧 R-77 本地 OCR 判空后重传）
    for index, line in enumerate(lines):
        # 票面 Code 有值就照用：ERP 认这些码（用户 2026-11-22 明确：
        # "RNTL-00... 你放心，我都是这么做的，ERP 不会不认，上传没问题"）。
        # 只有票面 Code 为空时，才按禁用分组的起始编号补号。
        if str(line.get("code") or "").strip():
            continue
        if reuse and index < len(reuse) and str(reuse[index] or "").strip():
            old = str(reuse[index]).strip()
            owner = (registry.get(old) or {}).get("invoice")
            # 只沿用「按本分组规则发出来的号」：格式必须是 规则前缀 + 同位数数字。
            # 2026-11-22 实测：000094 上次被误用复验结果填了 M12-01…，这次又被当成「本票上次的号」沿用。
            rule0 = table.get(str(line.get("stock_group") or "").strip().casefold())
            m0 = re.fullmatch(r"(.*?)(\d+)$", str((rule0 or {}).get("start_code") or "").strip())
            shaped = bool(rule0 and not rule0.get("enabled") and m0
                          and re.fullmatch(re.escape(m0.group(1)) + r"\d{%d}" % len(m0.group(2)), old))
            # 用户改过起始编号（2026-11-23：手工录票用掉了一段号，再把起始编号调到后面）：
            # 低于用户设定起点（floor）的旧号可能已被用户用掉，不再沿用，按新起点重发
            if shaped and m0:
                key0 = (f"{company_id}:{str(line.get('stock_group') or '').strip()}"
                        if company_id not in (None, "") else str(line.get("stock_group") or "").strip())
                floor = (state.get(key0) or {}).get("floor")
                if floor is not None and int(old[len(m0.group(1)):]) < int(floor):
                    shaped = False
            if shaped and owner in (None, "", invoice) and (registry.get(old) or {}).get("status") != "discarded":
                # 同一张票上次分到的号：照用（不白吃编号），并登记归属
                line["code"] = old
                line["code_generated"] = True
                line["code_group"] = str(line.get("stock_group") or "").strip()
                registry.setdefault(old, {"invoice": invoice, "status": "issued"})
                changed = True
                continue
            # 2026-11-22 实测：000095 沿用的 MTRL-04513 早已属于 INV-26-1-000188 → ERP 描述被替换。
            # 号属于别的票 = 重复，丢掉，下面重新发一个
        group = str(line.get("stock_group") or "").strip()
        rule = table.get(group.casefold())
        # 启用分组：ERP 里有这个组，票面没印 Code 就留空，不编造。
        if not rule or bool(rule.get("enabled")):
            continue
        start = str(rule.get("start_code") or "").strip()
        match = re.fullmatch(r"(.*?)(\d+)$", start)
        if not match:
            continue
        prefix, digits = match.group(1), match.group(2)
        key = f"{company_id}:{group}" if company_id not in (None, "") else group
        record = state.get(key) or {"start": start, "next": int(digits)}
        # 用户 2026-11-22 规则：起始编号以编码规则为准，但绝不往回发——取「规则起始」与「历史已发最高」较大者；
        # 发出的号已在已发台账里（重复）就丢掉、再往后发一个。
        offset = max(int(digits), int(record.get("next", int(digits))))
        code = f"{prefix}{offset:0{len(digits)}d}"
        while code in registry:
            offset += 1
            code = f"{prefix}{offset:0{len(digits)}d}"
        line["code"] = code
        line["code_generated"] = True
        line["code_group"] = group          # 发号用的原分组（之后 stock_group 会被换成替代组），重发要用
        registry[code] = {"invoice": invoice, "status": "issued"}
        record["start"] = start
        record["next"] = offset + 1
        state[key] = record
        NEXT_CODES[group] = f"{prefix}{offset + 1:0{len(digits)}d}"
        changed = True
    if changed:
        from ..paths import atomic_write_text
        atomic_write_text(p, json.dumps(state, ensure_ascii=False, indent=2))
        save_code_registry(company_id, registry, p)
    return lines


# 每次 build() 结束时各分组「下一个编号」，界面据此回写发票编码规则的起始编号（用户 2026-11-22 要求）
NEXT_CODES: dict[str, str] = {}


def next_codes_for(rules: list[dict] | None, company_id, state_path: Path | str = CODE_STATE) -> dict[str, str]:
    """每个禁用分组「下一个要发的编号」= max(规则起始, 历史已发最高+1)，且跳过已发台账里的号。

    界面据此把发票编码规则的起始编号回写成最新（用户 2026-11-22：让那里永远是最新的，下次不用再填）。
    """
    p = Path(state_path)
    try:
        state = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
    except (OSError, json.JSONDecodeError):
        state = {}
    registry = load_code_registry(company_id, p)
    out: dict[str, str] = {}
    for rule in rules or []:
        name = str((rule or {}).get("name") or "").strip()
        start = str((rule or {}).get("start_code") or "").strip()
        match = re.fullmatch(r"(.*?)(\d+)$", start)
        if not name or bool(rule.get("enabled")) or not match:
            continue
        prefix, digits = match.group(1), match.group(2)
        key = f"{company_id}:{name}" if company_id not in (None, "") else name
        if _rule_edited_by_user(start, state.get(key)):
            continue                      # 用户改过的起始编号原样保留，不回写覆盖（2026-11-23）
        offset = max(int(digits), int((state.get(key) or {}).get("next", int(digits))))
        code = f"{prefix}{offset:0{len(digits)}d}"
        while code in registry:
            offset += 1
            code = f"{prefix}{offset:0{len(digits)}d}"
        if code != start:
            out[name] = code
    return out


def _registry_path(state_path: Path | str) -> Path:
    return Path(state_path).with_name("gs-code-registry.json")


def load_code_registry(company_id, state_path: Path | str = CODE_STATE) -> dict:
    """已发编号台账：{编码: {invoice, status}}，按公司 id 分。status：issued / discarded（ERP 里撞号被丢弃）。"""
    path = _registry_path(state_path)
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, json.JSONDecodeError):
        data = {}
    return dict(data.get(str(company_id)) or {})


def save_code_registry(company_id, registry: dict, state_path: Path | str = CODE_STATE) -> None:
    from ..paths import atomic_write_text
    path = _registry_path(state_path)
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, json.JSONDecodeError):
        data = {}
    data[str(company_id)] = registry
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=1))


def reissue_code(old_code: str, group: str, invoice: str, rules: list[dict] | None,
                 company_id, state_path: Path | str = CODE_STATE) -> str:
    """录入时发现应用发的号在 ERP 里已被占用：把旧号记为 discarded，按规则单独再发一个新号。"""
    line = {"code": "", "stock_group": group}
    registry = load_code_registry(company_id, state_path)
    registry[str(old_code)] = {"invoice": invoice, "status": "discarded"}
    save_code_registry(company_id, registry, state_path)
    _assign_codes([line], rules, state_path=state_path, company_id=company_id, invoice=invoice)
    return str(line.get("code") or "")


def _pick_cost_center(source_pdf: object, records: list) -> str:
    """按发票所在目录名匹配成本中心（DURMA PP12 → Z-0014 DURMA PP 12 …）。"""
    if not source_pdf or not records:
        return ""
    folder = Path(str(source_pdf)).parent
    names = [folder.name] + [parent.name for parent in list(folder.parents)[:4]]
    for name in names:
        # 2026-12-07 实测：录完一批后没录的票被归到「Alpha Project(1)」这类目录，
        # 带「(1)」匹配不上，补录的 2341 成本中心为空。去掉目录名末尾的 (N) / （N） 再比
        name = re.sub(r"\s*[(（]\d+[)）]\s*$", "", name)
        target = _squash(name)
        if len(target) < 5:
            continue
        for record in records:
            if target in (_squash(record.name), _squash(record.code)):
                return record.code
    return ""


_ARABIC_CHARS = re.compile(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]+")
CODE_OVERRIDES = DATA_DIR / "code-overrides.json"


def _ascii_norm(text: str) -> str:
    return re.sub(r"[^0-9a-z]+", "", str(text or "").lower())


def dedupe_description(text: str) -> str:
    """去掉「原文英文 + 译文」被写两遍的情况。

    2026-11-21 实测：票面是「英文 + 阿语意译」时，模型会把英文原样写一遍、
    再把阿语翻成英文写第二遍（'Palm Olein Oil 17ltr Palm oil 17 liters'），
    prompt 明确禁止重复也压不住。这里按相似度兜底：同一句话出现两遍只留一遍。
    不同含义的双语描述相似度低，不会被合并。
    """
    import difflib
    t = str(text or "").strip()
    if not t:
        return t
    if " / " in t:
        left, right = t.split(" / ", 1)
        if left.strip() and right.strip():
            if difflib.SequenceMatcher(None, _ascii_norm(left), _ascii_norm(right)).ratio() >= 0.55:
                return left.strip(" .")
        return t
    words = t.split()
    if len(words) >= 6:
        half = len(words) // 2
        left, right = " ".join(words[:half]), " ".join(words[half:])
        if difflib.SequenceMatcher(None, _ascii_norm(left), _ascii_norm(right)).ratio() >= 0.55:
            return left
    return t


def english_only(text: str) -> str:
    """Description 只留英文、压成一行、去掉重复的译文。

    票面常见「英文 / 阿语」双写，直接去掉阿语段，再把残留的分隔符收干净。
    """
    raw = str(text or "")
    if not raw.strip():
        return ""
    cleaned = _ARABIC_CHARS.sub("", raw)
    cleaned = re.sub(r"\s*/\s*$", "", cleaned)
    cleaned = re.sub(r"^[\s/·•\-]+", "", cleaned)
    # 票面描述常带换行（'Palm Olein Oil 17ltr\nPalm oil 17 liters'）。
    # 只压缩连续空白会留下单个 \n，粘贴到 Excel 时被当成新行，
    # 后半句直接落到 SlNo 列（2026-11-21：不能在 SlNo 列中存储 <Palm oil 17 liters>）。
    cleaned = re.sub(r"\s+", " ", cleaned)
    return dedupe_description(cleaned.strip(" /·•-,"))


def _apply_code_overrides(lines: list[dict], invoice_no: str) -> list[dict]:
    """人工指定的 Code 覆盖：识别把 SERV-00002 读成 SERV-0002 这种要能纠回。

    文件格式：{"票号": {"行号(从1起)": "正确 Code"}}。存在即覆盖，优先级最高。
    """
    path = CODE_OVERRIDES
    if not path.is_file():
        return lines
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return lines
    rows = (data or {}).get(str(invoice_no)) or {}
    if not isinstance(rows, dict):
        return lines
    for index, line in enumerate(lines, start=1):
        value = rows.get(str(index))
        if value is not None and str(value).strip():
            line["code"] = str(value).strip()
    return lines


def _lines(payload: dict) -> list[dict]:
    out = []
    for line in payload.get("lines") or []:
        qty = _dec(line.get("quantity"))
        price = _dec(line.get("unit_price"))
        code = ascii_digits(line.get("code") or "").strip()
        # 模型会把多个编码拼成一条（'PR-81105 /17721/PR-81105/N7721/100'），
        # ERP 的 GSCode 有 MaxLength，整串粘贴直接报列超长、整票失败（2026-11-21 实测）。
        # 取第一个片段作为真实编码。
        if len(code) > 20:
            first = re.split(r"[\s/]+", code)[0]
            code = first[:20] if 0 < len(first) <= 20 else code[:20]
        out.append(
            {
                "code": code,
                "description": english_only(line.get("description") or ""),
                "quantity": _fmt(qty) if qty is not None else (line.get("quantity") or ""),
                "unit_price": _fmt(price) if price is not None else (line.get("unit_price") or ""),
                "stock_group": _stock_group(line, payload),
                # uom 是 GSUoM（Byte 编号），unit 是单位文本（PCS/SET…）。
                # ERP 表单的 UnitRateMethod 常因 uom 为空而空白，两者都要给。
                "uom": int(line.get("uom") or 1),
                # 单位绝不写阿语（用户 2026-12-05）：能对照就换英文，对照不上清空、交给单位推断
                "unit": _english_unit(line.get("unit")),
            }
        )
    return out


_ERP_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]*$")


def drop_unusable_codes(lines: list[dict]) -> str:
    """R-128：票面印的编码 ERP 用不了就清空，交给 _assign_codes 自动发 MTRL-… 号。返回说明，没动过为空串。

    2026-12-08 实测：SI-004 印的「AFC #004」（带 # 和空格）上传后明细一片空白、返回表单报
    「Cannot continue saving with errors」，重试 19 分钟失败；0001-4 两行都印「0001」，同一凭证里编码重复，
    上传后明细同样一直空白。两种都清掉编码重新发号。
    """
    from collections import Counter
    codes = [str(line.get("code") or "").strip() for line in lines]
    seen = Counter(c.upper() for c in codes if c)
    dropped = []
    for line, code in zip(lines, codes):
        if not code:
            continue
        if not _ERP_CODE_RE.match(code):
            reason = "含 ERP 不收的字符"
        elif seen[code.upper()] > 1:
            reason = "同一张票里重复"
        else:
            continue
        line["code"] = ""
        dropped.append(f"{code}（{reason}）")
    return ("票面编码 ERP 用不了，改为自动发号：" + "、".join(dropped) + "（R-128）") if dropped else ""


def _english_unit(unit) -> str:
    from .units import english_unit
    return english_unit(str(unit or "").strip())


def preflight_for(invoice_no: str, preflight_dir: Path | str = DEFAULT_PREFLIGHT_DIR) -> dict | None:
    """按发票号找回对应的预检 payload（单票核对要拿票面金额）。"""
    import json
    folder = Path(preflight_dir)
    if not folder.is_dir():
        return None
    for path in sorted(folder.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        payload = data.get("payload") or {}
        if str(payload.get("invoice_no", "")).strip() == str(invoice_no).strip():
            return payload
    return None


SUPPLIER_STATUS_LABEL = {
    "existing": "老供应商",
    "duplicate": "多条台账",
    "candidate": "名称近似",
    "new": "新供应商",
    "manual": "手工指定",
}


def _supplier_status(payload: dict) -> str:
    """在生成表格阶段就判定这张票的供应商属于哪一类。

    account 有值 = 台账里已登记（老供应商）；没值但有多条候选 = ERP 里重复建档；
    一条候选 = 名称近似但 VAT 没对上；什么都没有 = 新供应商。
    """
    account = (payload.get("supplier_account") or "").strip()
    matching = payload.get("matching") or {}
    status = (matching.get("supplier") or "").strip()
    candidates = payload.get("supplier_candidates") or []
    if status == "manual":
        return "manual"
    if account:
        return "existing"
    if len(candidates) >= 2:
        return "duplicate"
    if status == "candidate" or candidates:
        return "candidate"
    return "new"


def _date_sanity(text) -> str | None:
    """发票日期的年份是否明显不合理。返回问题描述，正常返回 None。

    模型会把年份读错：2026-11-20 实测，`8850169481 2026-10-18.pdf` 被识别成
    `18.10.2028`。这种错一旦进 ERP，期间、VAT 申报期全跟着错，而且很难回查。
    容忍范围定为 [今年-2, 今年+1]：跨年补录能覆盖，明显错的直接标出来。
    """
    if not text:
        return None
    raw = str(text).strip()
    match = re.search(r"(20\d{2})[-./](\d{1,2})[-./](\d{1,2})", raw)      # 2026-10-18
    year = int(match.group(1)) if match else None
    if year is None:
        match = re.search(r"(\d{1,2})[-./](\d{1,2})[-./](20\d{2})", raw)  # 18.10.2026
        if match:
            year = int(match.group(3))
    if year is None:
        match = re.search(r"\b(20\d{2})\b", raw)                          # 18 Oct 2026
        if match:
            year = int(match.group(1))
    if year is None:
        return None
    current = datetime.now().year
    if not (current - 2 <= year <= current + 1):
        return f"日期年份可疑：识别为 {year}，当前 {current}（{raw}）"
    return None


_FINGERPRINTS: dict[str, str] = {}


def _batch_fingerprint(batch_dir: Path) -> str:
    """识别批次的 rule_fingerprint（初次 seven-fields-a4-v1 / 定向复查 …-recheck-v1 / 复验 verify-pass-v1）。"""
    key = str(batch_dir)
    if key not in _FINGERPRINTS:
        try:
            data = json.loads((Path(batch_dir) / "batch.json").read_text(encoding="utf-8"))
            _FINGERPRINTS[key] = str(data.get("rule_fingerprint") or "")
        except (OSError, json.JSONDecodeError):
            _FINGERPRINTS[key] = ""
    return _FINGERPRINTS[key]


def _source_from_batch(extraction_path, identity) -> str:
    """从同目录 batch.json 里取这张票的原始 PDF 路径。

    录入阶段要按这个路径打开 PDF，缺失就会逐票报"找不到 PDF"（2026-11-20 实测
    7 票全挂）。extraction.json 本身只有 identity 哈希，路径在 batch.json 的
    files[identity]["source"] 里。
    """
    if not identity:
        return ""
    batch_file = Path(extraction_path).parent / "batch.json"
    if not batch_file.is_file():
        return ""
    try:
        batch = json.loads(batch_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    entry = (batch.get("files") or {}).get(str(identity))
    if not isinstance(entry, dict):
        return ""
    source = str(entry.get("source") or "")
    if source:
        return source
    root = str(batch.get("root") or "")
    rel = str(entry.get("relative_path") or "")
    return str(Path(root) / rel) if root and rel else ""


def _iso_date(value):
    """票面日期统一成 ISO（YYYY-MM-DD）。

    录入脚本按 date.fromisoformat 读 entry，而不同模型返回的写法五花八门
    （18.10.2026 / 10/31/2026 / 26 Oct 2026 / 31-Oct-2026，2026-11-20 实测），
    不统一就会在录入每张票时 ValueError。解析失败保留原值，由 _date_sanity 标问题。
    """
    if not value:
        return value
    try:
        from .payload import parse_date
        return parse_date(value).isoformat()
    except Exception:
        return value


def _payload_from_extraction(doc: dict) -> dict | None:
    """把 fast_batch 的 extraction.json 转成 build() 需要的 payload。

    为什么需要这个转换：识别产出的是 {identity, original_model_output, candidate}，
    而 build() 原本只认 PREFLIGHT-*.json 里的 {payload}。两条链路的目录和结构都不一致
    （识别写 output_root/company-*/phase2ba3-ai/，预检读 output/preflight/），
    结果就是识别成功了、表格却永远是空的（2026-11-20 用户反复反馈）。
    """
    out = doc.get("original_model_output") or {}
    info = out.get("invoice_info") or {}
    supplier = out.get("supplier_info") or {}
    totals = out.get("totals") or {}
    from .payload import _supplier_details
    number = info.get("supplier_invoice_no")
    if not number and not (out.get("items") or totals):
        return None
    # 2026-11-23 实测：12000142 识别「成功」但票号为空，原来这里直接 return None，整张票悄悄从清单消失。
    # 现在照样生成，票号留空，由 build 用文件名票号做临时键并标阻断问题，等人工在「修改票面信息」里填。
    # 只清空白：首尾空白、括号内侧多出的空格（识别出「( 2026-50 )」，票面是「(2026-50)」）。不改任何字符
    number = re.sub(r"([(\[（])\s+|\s+([)\]）])", lambda m: m.group(1) or m.group(2), str(number or "")).strip()
    lines = []
    for item in out.get("items") or []:
        if not isinstance(item, dict):
            continue
        flat = {k: v for k, v in item.items() if not isinstance(v, dict)}
        # items 里没有 description 字段，只有 original_description / english_description；
        # 直接整条拷过去会让 ERP 明细描述整列空白（2026-11-20 实测 7 票全空，
        # 凭证明细没有描述就是废单）。
        if not str(flat.get("description") or "").strip():
            flat["description"] = (flat.get("english_description")
                                   or flat.get("original_description") or "").strip()
        lines.append(flat)
    return {
        "invoice_no": number,
        "invoice_date": _iso_date(info.get("invoice_date")),
        "supply_date": _iso_date(info.get("supply_date")),
        # 台账核验（打开 Ledger Account 详情补空字段）依赖这个字段；
        # 新流程原来没生成它，erp_entry.sync_supplier_fields 第一行就
        # `if not details: return`，整步被静默跳过（2026-11-20 用户现场发现）。
        "supplier_details": _supplier_details(supplier),
        "supplier_name": supplier.get("supplier_name"),
        "supplier_vat_number": supplier.get("supplier_vat_number"),
        # 本公司 VAT，供 erp_entry 判断「供应商 VAT 是否被识别成我方」
        "company_vat": "",  # build 里按当前公司配置填
        "supplier_address": supplier.get("street_name"),
        "amount_before_tax": totals.get("amount_before_tax"),
        "vat_amount": totals.get("vat_amount"),
        "invoice_total": totals.get("invoice_total"),
        # R-124：票面印的整单折扣（识别 discounts 合计）。原来丢掉，明细合计比折后税前多出折扣额时
        # R-115 当成「说不出原因的差额」不摊，录进 ERP 的 VAT / Total 都偏高（2026-12-08 票 70 折扣 700）
        "discount_total": _discount_total(out.get("discounts")),
        "lines": lines,
        # 来源是 AI 识别产物：表格打「已识别」标记
        "recognized": True,
    }


def _discount_total(discounts) -> str:
    """识别 discounts 列表的金额合计（取绝对值）；没有或读不出返回空串。"""
    total = Decimal(0)
    for item in discounts or []:
        amount = _dec((item or {}).get("amount")) if isinstance(item, dict) else None
        if amount is not None:
            total += abs(amount)
    return _fmt(total) if total > 0 else ""


def printed_discount_note(lines: list[dict], net_total, discount_total) -> str:
    """R-124：明细合计 − 票面税前 正好等于票面印的整单折扣（误差 ≤ 0.05）→ 是折扣票，返回说明；否则空串。

    票面税前已经是折后金额时，reconcile_discount_net 的恒等式不触发，R-115 又把大差额当成说不出原因，
    明细按折前单价录，ERP 的 VAT / Total 比票面高出折扣 × 15%。有了这个说明，build 就按折扣票把差额摊进各行单价。
    """
    net, discount = _dec(net_total), _dec(discount_total)
    if net is None or discount is None or discount <= 0 or not lines:
        return ""
    line_sum = Decimal(0)
    for line in lines:
        qty, price = _dec(line.get("quantity")), _dec(line.get("unit_price"))
        if qty is None or price is None:
            return ""
        line_sum += qty * price
    if abs((line_sum - net) - discount) > Decimal("0.05"):
        return ""
    return f"票面整单折扣 {_fmt(discount)}：明细合计 {_fmt(line_sum)} − 折扣 = 税前 {_fmt(net)}，按折扣票摊到各行单价（R-124）"


DEFAULT_EXTRACTION_ROOT = EXTRACTION_DIR


def normalize_vat(value) -> str:
    """VAT → 去空格/横线、阿拉伯-印度数字转普通数字。含字母等非数字字符时原样（去首尾空白）返回。

    识别偶尔给出 "٣١٠..." 或 "310 123 ..."；不规整的话台账按 VAT 匹配不上，会被误判成新供应商（B2）。
    """
    import unicodedata
    text = str(value if value is not None else "").strip()
    if not text:
        return ""
    compact = re.sub(r"[\s\-]", "", text)
    if compact and all(unicodedata.decimal(ch, None) is not None for ch in compact):
        return "".join(str(unicodedata.decimal(ch)) for ch in compact)
    return text


def vat_format_issue(vat) -> str:
    """沙特 VAT：15 位数字、首尾为 3（ZATCA 规则）。不合规返回问题描述，合规或为空返回 ""。"""
    value = normalize_vat(vat)
    if not value:
        return ""
    if not re.fullmatch(r"3\d{13}3", value):
        return f"供应商VAT格式不对（{value}，应为 15 位、首尾为 3）"
    return ""


def resolve_vat_with_qr(recognized_vat, qr: dict | None, company_vat: str = "",
                        ledger_vats: set[str] | None = None) -> tuple[str, str]:
    """用 ZATCA 二维码里的合法 15 位 VAT 纠正识别出的供应商 VAT，两种情况：

    1. 识别值位数不对（非 15 位，如模型漏读成 13/14 位或多了 1 位）；
    2. R-50 补充（用户 2026-12-07 定）：识别值是 15 位但与二维码不同，而二维码 VAT 在供应商台账里有
       ——模型读错一两位（实测 1124-1130 有 14 张，二维码与台账一致），按二维码纠正。
       二维码 VAT 不在台账里时仍不覆盖（2079363R 实测供应商二维码会写错）。

    二维码 VAT 为我方税号、或与识别值差异过大（不像读错，像另一家）时都不用。
    返回 (最终VAT, 纠偏说明；未纠偏为空串)。
    """
    from difflib import SequenceMatcher
    rec = normalize_vat(recognized_vat)
    if not rec:
        return rec, ""
    if not isinstance(qr, dict) or qr.get("status") != "ok":
        return rec, ""
    qr_vat = normalize_vat((qr.get("fields") or {}).get("seller_vat"))
    if not qr_vat or vat_format_issue(qr_vat) or qr_vat == rec:
        return rec, ""
    if company_vat and qr_vat == normalize_vat(company_vat):
        return rec, ""
    if SequenceMatcher(None, rec, qr_vat).ratio() < 0.75:
        return rec, ""
    if len(rec) != 15 and vat_format_issue(rec):
        return qr_vat, f"供应商VAT按ZATCA二维码纠偏：{rec} → {qr_vat}"
    if ledger_vats and qr_vat in ledger_vats:
        return qr_vat, f"供应商VAT按ZATCA二维码纠正（二维码与台账一致）：{rec} → {qr_vat}"
    return rec, ""


def _edit_distance(a: str, b: str) -> int:
    """带相邻交换的编辑距离（Damerau）。VAT 读错常见的是错一位或两位颠倒（868 读成 686 = 2）。"""
    prev2: list[int] | None = None
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
            if prev2 is not None and i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                cur[j] = min(cur[j], prev2[j - 2] + 1)
        prev2, prev = prev, cur
    return prev[-1]


# 公司类词 + 行业通用词都去掉，只比能区分公司的词。真实台账实测：只去公司类词时，
# GOLDEN TIRE / MODERN CENTER FOR TIRES、两家 Building Materials 都会被判成「名称相近」
_NAME_NOISE = re.compile(
    r"\b(company|co|est|establishment|corporation|corp|trading|trade|for|the|al|and|of|ltd|llc|l\.l\.c|limited|"
    r"branch|contracting|group|inc|maintenance|building|materials|tires?|car|cars|auto|workshop|services?|"
    r"equipment|rental|engineering|engineers?|consulting|consultants?|supplies|supply|center|centre|modern|"
    r"saudi|arabia|arabian|industrial|industries|factory|dev|development|general|international|national)\b"
    r"|شركة|مؤسسة|للتجارة|التجارية|لتجارة|والتجارة|المحدودة|فرع|ذ\.م\.م|صيانة|لصيانة|السيارات|مواد|لمواد|البناء"
    r"|الحديثة|حديث|مركز|للإطارات|الإطارات|لتأجير|تأجير|المعدات|للمقاولات|المقاولات|للاستشارات|الهندسية"
    r"|السعودية|العربية|بنشر|للتنمية|للخدمات|الخدمات|مصنع|[^\w\s]")


def _name_core(text) -> str:
    return re.sub(r"\s+", " ", _NAME_NOISE.sub(" ", str(text or "").casefold())).strip()


def _names_alike(face_names, record, threshold: float = 0.6) -> bool:
    """票面名（英 / 阿）和台账名（英 / 阿）有一对像就算像：去掉公司类、行业类词后互相包含或相似度 ≥ threshold。"""
    from difflib import SequenceMatcher
    ledger = [n for n in (_name_core(record.name), _name_core(getattr(record, "name_ar", ""))) if len(n) >= 3]
    for face in (_name_core(n) for n in face_names):
        if len(face) < 3:
            continue
        for led in ledger:
            if face in led or led in face or SequenceMatcher(None, face, led).ratio() >= threshold:
                return True
    return False


def near_vat_supplier_gate(vat, face_names, records, qr_vat: str = "") -> tuple[str, str, str]:
    """R-123（用户 2026-12-08：新建供应商一定要严格）：准备新建之前，查台账有没有 VAT 只差 1~2 位的老供应商。

    1124-1130 批实测：DeepSeek 把 VAT 读错一两位（377257951900003 → 377258951900003、
    377962193600003 → 377662193600003、377599616400003 → 377599161400003），台账按 VAT 对不上、
    阿语名又对不上英文台账，就新建了 L02334 / L02397 / L02332 三个重复档案；ERP 档案删不掉，只能堵在新建之前。

    返回 (动作, 代码, 说明)：
      ("use", Lxxx, ...)   VAT 近似且名称像 → 就是这家，用老代码（同一家读错 VAT 比新开一家可能大得多）
      ("block", Lxxx, ...) VAT 近似但名称不像，二维码也没证实票面 VAT → 不敢新建也不敢套，拦下
      ("", "", "")         没有近似的，照常新建
    """
    rec = normalize_vat(vat)
    if not rec or len(rec) != 15:
        return "", "", ""
    near = []
    for r in records or []:
        rv = normalize_vat(getattr(r, "vat", ""))
        if not rv or len(rv) != 15 or rv == rec:
            continue
        # 快速预筛：错位 ≤ 4（含两位颠倒），或首尾重合 ≥ 12 位（漏一位又多一位），才算编辑距离
        if sum(x != y for x, y in zip(rec, rv)) > 4:
            p = next((i for i, (x, y) in enumerate(zip(rec, rv)) if x != y), 15)
            s = next((i for i, (x, y) in enumerate(zip(rec[::-1], rv[::-1])) if x != y), 15)
            if p + s < 12:
                continue
        dist = _edit_distance(rec, rv)
        if dist <= 2:
            near.append((dist, r, rv))
    if not near:
        return "", "", ""
    near.sort(key=lambda t: t[0])
    # 差 1 位名称相似度 ≥ 0.6 算同一家；差 2 位要 ≥ 0.7（台账里差 2 位的不同公司很多，实测 217 / 1863）
    alike = [(d, r, rv) for d, r, rv in near if _names_alike(face_names, r, 0.6 if d == 1 else 0.7)]
    codes = {r.code for _d, r, _rv in alike}
    if len(codes) == 1:
        d, r, rv = alike[0]
        return ("use", r.code,
                f"新建供应商拦截（R-123）：识别 VAT {rec} 与台账 {r.code}（{rv}，{r.name}）只差 {d} 位且名称相近，"
                f"按老供应商录，不新建；请核对票面 VAT")
    if normalize_vat(qr_vat) == rec:
        return "", "", ""   # 二维码证实票面 VAT 就是这个号：近似的是另一家
    one = [(d, r, rv) for d, r, rv in near if d == 1]
    if not one and len(codes) <= 1:
        return "", "", ""   # 只有差 2 位、名称又不像的：多半是另一家，照常新建
    d, r, rv = (one or near)[0]
    why = "名称也相近的不止一家" if len(codes) > 1 else "名称对不上"
    return ("block", r.code,
            f"新建供应商拦截（R-123）：识别 VAT {rec} 与台账 {r.code}（{rv}，{r.name}）只差 {d} 位，{why}，"
            f"二维码也没证实票面 VAT；不新建，请核对票面 VAT 后在「修改票面信息」里改")


def reconcile_discount_net(payload: dict) -> str:
    """折扣票自动闭合：识别把折前小计填进税前金额导致「税前 + VAT ≠ 含税」时，
    若 (含税 - VAT) 严格小于原税前且满足沙特 15% 税率（误差 ≤ 0.05 SAR），改用折后净额。
    """
    from decimal import Decimal, InvalidOperation
    if not amount_identity_issue(payload.get("amount_before_tax"), payload.get("vat_amount"), payload.get("invoice_total")):
        return ""
    try:
        net = Decimal(str(payload.get("amount_before_tax")).replace(",", ""))
        vat = Decimal(str(payload.get("vat_amount")).replace(",", ""))
        total = Decimal(str(payload.get("invoice_total")).replace(",", ""))
    except (InvalidOperation, TypeError, ValueError):
        return ""
    if net <= 0 or vat <= 0 or total <= 0:
        return ""
    implied_net = total - vat
    if implied_net <= 0 or implied_net >= net:
        return ""
    expected_vat = (implied_net * Decimal("0.15")).quantize(Decimal("0.01"))
    if abs(expected_vat - vat) > Decimal("0.05"):
        return ""
    discount = (net - implied_net).quantize(Decimal("0.01"))
    payload["amount_before_tax"] = f"{implied_net:.2f}"
    return f"折扣票按折后净额闭合：税前 {net} → {implied_net:.2f}（折扣 {discount}，15% VAT {vat}，含税 {total}）"


AMOUNT_KEYS = ("amount_before_tax", "vat_amount", "invoice_total")


def normalize_comma_amounts(payload: dict, lines: list[dict]) -> str:
    """票面金额只有逗号、没有点时（如 87,900），逗号可能是千分位也可能是小数点。

    两种读法分别算税前金额，与明细合计（数量×单价）比，取更接近的那种，三个金额统一按同一读法改写成标准小数。
    没有歧义或明细算不出来时不动。返回说明（改写过才有）。
    """
    from decimal import Decimal, InvalidOperation
    raw = {k: str(payload.get(k) or "").strip() for k in AMOUNT_KEYS}
    ambiguous = [v for v in raw.values() if v and "," in v and "." not in v]
    if not ambiguous:
        return ""
    try:
        line_sum = sum(Decimal(str(l.get("quantity") or 0)) * Decimal(str(l.get("unit_price") or 0)) for l in lines)
    except (InvalidOperation, ValueError):
        return ""
    if not line_sum or not raw["amount_before_tax"]:
        return ""

    def as_thousands(v: str) -> str:
        return v.replace(",", "")

    def as_decimal(v: str) -> str:
        return v.replace(",", ".") if v.count(",") == 1 else v.replace(",", "")

    try:
        thousands = Decimal(as_thousands(raw["amount_before_tax"]))
        decimal_ = Decimal(as_decimal(raw["amount_before_tax"]))
    except InvalidOperation:
        return ""
    if abs(decimal_ - line_sum) < abs(thousands - line_sum):
        for k, v in raw.items():
            if v and "," in v and "." not in v:
                payload[k] = as_decimal(v)
        return f"金额逗号按小数点处理（{raw['amount_before_tax']} → {payload['amount_before_tax']}，与明细合计 {line_sum} 一致）"
    for k, v in raw.items():
        if v and "," in v and "." not in v:
            payload[k] = as_thousands(v)
    return ""


def amount_identity_issue(amount_before_tax, vat_amount, invoice_total, tolerance: str = "0.05") -> str:
    """税前 + VAT = 含税总额。任一缺失不判；差额超过容差返回问题描述（B1）。

    容差 0.05：票面各项各自四舍五入到分，三项相加最多差几分钱，属正常。
    """
    from decimal import Decimal, InvalidOperation
    try:
        net, vat, total = (Decimal(str(v).replace(",", "")) for v in (amount_before_tax, vat_amount, invoice_total))
    except (InvalidOperation, TypeError, ValueError):
        return ""
    if any(v is None for v in (amount_before_tax, vat_amount, invoice_total)):
        return ""
    diff = net + vat - total
    if abs(diff) > Decimal(tolerance):
        return f"金额不闭合（税前 {net} + VAT {vat} ≠ 含税 {total}，差 {diff}）"
    return ""


def _invoice_tokens(filename: str) -> list[str]:
    """文件名里像票号的片段：按 = / 空格 / 下划线切开，含数字、去掉日期形态的片段。"""
    stem = Path(str(filename or "")).stem
    out = []
    for token in re.split(r"[=\s_]+", stem):
        token = token.strip()
        if len(token) < 4 or not re.search(r"\d", token):
            continue
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}|\d{4}|\d{8}", token):   # 日期 / 月日 不是票号
            continue
        if re.fullmatch(r"PUR-\d{4}-\d+", token, re.I):            # 已录入改名后的凭证号
            continue
        out.append(token)
    return out


def norm_invoice_no(value) -> str:
    """票号比对用：只留字母数字并转大写（文件名里不能有 /，所以分隔符一律不比）。"""
    return re.sub(r"[^0-9A-Z]", "", str(value or "").upper())


# 识别批次里只用于比对的辅助读取：复验 / 定向复查 / 票号核对。它们也写 extraction.json，但不是数据来源。
AUXILIARY_FINGERPRINT_KEYS = ("verify", "recheck", "invoice-no-check")


def is_auxiliary_fingerprint(fingerprint: str) -> bool:
    return any(key in str(fingerprint or "") for key in AUXILIARY_FINGERPRINT_KEYS)


def filename_invoice_token(invoice_no, source_pdf) -> tuple[str, str]:
    """识别票号与文件名票号的关系：("same" | "conflict" | "none", 文件名里的票号片段)。

    R-57（用户 2026-11-23，绝对不允许录错票号）：
    - 片段规整后与识别票号**完全相同** → same；
    - 一方是另一方的一部分（多读 / 漏读字符）→ conflict。原写法把「识别票号包含在文件名片段里」当一致，
      2079363R（漏了票面末尾的 I）对 2079363RI 被放过，录进 ERP 的票号错了；
    - 相似度 ≥ 0.8 → conflict（实测 ALPHA-DMO-005-015 vs 文件名 DEMO）；
    - 文件名里找不到像票号的片段 → none（很多文件名本来就不含票号）。
    """
    import difflib
    number = norm_invoice_no(invoice_no)
    if not source_pdf:
        return "none", ""
    # 2026-11-23 实测：文件名按规则写成「票号 日期.pdf」时，原来只在两个号「长得像」才报冲突，
    # 完全不同的号（SIN00013885 被识别成 12050619、4399 → 4308、票号读成日期）都被当成「文件名没有票号」放过；
    # 4 位数票号（3667）还被当成月日片段排除。文件名能按命名规则解析出票号时，一律严格比对。
    from .naming_rules import try_parse
    parsed = (try_parse(Path(str(source_pdf)).stem) or {}).get("invoice_no") or ""
    if parsed and re.search(r"\d", parsed):
        # 识别没读到票号（空）也算不一致：识别阶段据此重读票面（12000142 实测票号为空）
        if norm_invoice_no(parsed) != number:
            return "conflict", parsed
        # 字母数字一样、写法不一样（2026-11-23 实测「-202605-1 830」对文件名 202605-1830、
        # 「( 2026-50 )」对 (2026-50)）：用户定「按照票面」→ 识别阶段重读票面，以票面写法为准。
        # 文件名里不能有 \ / : * ? " < > |，这些字符的差异不算（2026/00155 对 202600155 一致）。
        raw = str(invoice_no or "").strip().upper()
        # 文件名里的 / 通常写成 - 或干脆省略（FGC/553 → FGC-553，2026/00155 → 202600155），两种都算同一写法
        variants = {re.sub(r'[\\/:*?"<>|]', "", raw), re.sub(r'[\\/:*?"<>|]', "-", raw)}
        return ("same", "") if parsed.upper() in variants else ("format", parsed)
    if len(number) < 4:
        return "none", ""
    tokens = _invoice_tokens(Path(str(source_pdf)).name)
    if any(norm_invoice_no(t) == number for t in tokens):
        return "same", ""
    best, best_ratio = "", 0.0
    for token in tokens:
        key = norm_invoice_no(token)
        if len(key) >= 4 and (number in key or key in number):
            return "conflict", token
        ratio = difflib.SequenceMatcher(None, number, key).ratio()
        if ratio > best_ratio:
            best, best_ratio = token, ratio
    if best_ratio >= 0.8:
        return "conflict", best
    return "none", ""


def invoice_filename_issue(invoice_no, source_pdf) -> str:
    """识别票号 vs 文件名里的票号（A5 / R-57），不一致返回问题文字。"""
    status, token = filename_invoice_token(invoice_no, source_pdf)
    if status == "conflict":
        return f"票号与文件名不一致（识别 {invoice_no}，文件名 {token}）"
    if status == "format":
        return (f"票号写法与文件名不同（识别「{invoice_no}」，文件名「{token}」），要按票面写法录："
                f"点「单独重新识别」重读票面，或在「修改票面信息」里填票面票号")
    return ""


def rename_to_face(source_pdf, file_token, face) -> str:
    """R-116（用户 2026-12-07：文件名与票面不一致一切以票面为准，直接改文件名）：
    把文件名里的旧票号换成票面票号（不允许的字符换成 -），其余部分（日期）不动。
    文件不在、已是 PUR- 已录命名、目标已存在都不改。返回新路径，没改返回空串。"""
    src = Path(str(source_pdf or ""))
    if not src.is_file() or re.match(r"^PUR-\d", src.stem, re.IGNORECASE):
        return ""
    safe = re.sub(r'[\\/:*?"<>|]+', "-", str(face or "").strip())
    if not safe:
        return ""
    stem, token = src.stem, str(file_token or "").strip()
    if token and token in stem:
        new = stem.replace(token, safe, 1)
    else:
        tail = re.search(r"\s+\d{4}-\d{1,2}-\d{1,2}.*$", stem)
        new = safe + (tail.group(0) if tail else "")
    dst = src.with_name(new + src.suffix)
    if dst == src or dst.exists():
        return ""
    try:
        src.rename(dst)
    except OSError:
        return ""
    return str(dst)


def filename_fallback_no(invoice_no, source_pdf, check: dict | None) -> str:
    """R-122（用户 2026-12-07：读出来的票号已认定是错的、文件名又是对的，就直接用文件名里的票号）。

    认定识别读错的两种情况（返回文件名票号，否则返回空串）：
    1. 票面复核 verdict=unclear：首次识别和重读票面两次结果都不同，识别本身不可靠；
    2. 没做票面复核，识别票号与文件名票号只差一两个字符（规整后相似度 ≥ 0.8、长度差 ≤ 2），
       典型看错字（实测 Kappa：DeepSeek 两次读成 Kappa-DEMQ-INV-64，文件名 Kappa-DEMO-INV-6.4）。
    复核确认「两次读票面一致、文件名写错」（filename_wrong / renamed）时仍以票面为准（R-116），不走这里。
    文件名必须按命名规则写了票号（「票号 日期.pdf」），已录命名（PUR-…）不算。
    """
    import difflib
    verdict = (check or {}).get("verdict")
    if verdict in ("filename_ok", "filename_wrong", "renamed", "filename_used"):
        return ""
    stem = Path(str(source_pdf or "")).stem
    if not stem or re.match(r"^PUR-\d", stem, re.IGNORECASE):
        return ""
    from .naming_rules import try_parse
    parsed = str((try_parse(stem) or {}).get("invoice_no") or "").strip()
    if not parsed or not re.search(r"\d", parsed):
        return ""
    at = stem.upper().find(parsed.upper())          # 命名规则解析结果是大写，取文件名里的原样写法
    if at >= 0:
        parsed = stem[at:at + len(parsed)]
    a, b = norm_invoice_no(invoice_no), norm_invoice_no(parsed)
    if not b or a == b:
        return ""
    if verdict == "unclear":
        return parsed
    if verdict:
        return ""
    if a and abs(len(a) - len(b)) <= 2 and difflib.SequenceMatcher(None, a, b).ratio() >= 0.8:
        return parsed
    return ""


def fill_single_lump_line(lines: list[dict], net_total) -> str:
    """R-121（2026-12-07 实测 Kappa-DEMO-INV-6.4：Gemini 2.5/3.5、DeepSeek 都只读出一行
    「INVOICE FOR THE MONTH OF SEPTEMBER 2026」，没有数量和单价）：票面本来就是整票一行总价。
    只在「恰好一行、数量和单价都没有、行金额为空或等于票面税前」时补成数量 1、单价 = 税前；返回提示，没补返回空串。"""
    net = _dec(net_total)
    if net is None or net <= 0 or len(lines) != 1:
        return ""
    line = lines[0]
    if _dec(line.get("quantity")) is not None or _dec(line.get("unit_price")) is not None:
        return ""
    amount = _dec(line.get("line_amount"))
    if amount is not None and abs(amount - net) > Decimal("0.01"):
        return ""
    line["quantity"] = "1"
    line["unit_price"] = str(net.quantize(Decimal("0.01")))
    return f"整票只有一行且没印数量和单价，按数量 1、单价 {line['unit_price']}（票面税前）录入，请在检查环节核对"


def already_face_named(source_pdf, face) -> bool:
    """R-119（2026-12-07 实测 2601026351 / 1220694）：文件名开头已经是票面票号（上次生成时已改名）。"""
    safe = re.sub(r'[\\/:*?"<>|]+', "-", str(face or "").strip())
    stem = Path(str(source_pdf or "")).stem
    if not safe or not stem:
        return False
    return stem == safe or bool(re.match(re.escape(safe) + r"(\s|$)", stem))


def invoice_no_check_issue(check: dict | None, invoice_no) -> tuple[str, str]:
    """识别阶段票号复核（fast_batch 写在 .review.json 的 invoice_no_check）的结论 → (级别, 文字)。

    verdict：filename_ok = 重读票面与文件名一致（首次识别读错，已按票面更正）；
             filename_wrong = 重读票面仍是识别值（文件名写错，必须先改文件名）；
             unclear = 重读结果两边都不是。
    """
    check = check or {}
    verdict = check.get("verdict")
    face, name = check.get("face") or "", check.get("filename") or ""
    if verdict == "filename_ok":
        return "info", f"票号按票面复核更正：{check.get('recognized')} → {face}（与文件名一致）"
    if verdict == "renamed":
        return "info", f"文件名按票面票号改正：{name} → {face}（两次读票面一致，R-116）"
    if verdict == "filename_used":
        return "warn", f"票号按文件名录入：识别 {check.get('recognized')} 判定为读错，用文件名 {name}（R-122），请在检查环节核对"
    if verdict == "filename_wrong":
        return "error", f"文件名票号写错：票面 {face or invoice_no}，文件名 {name}，请先把文件名改成票面票号"
    if verdict == "unclear":
        return "error", (f"票号复核不一致：首次识别 {check.get('recognized')}、文件名 {name}、"
                         f"重读票面 {face or '读不到'}，请人工看票面确认")
    return "", ""


# 问题分级（B3）：info = 已自动处理、仅提示；warn = 建议看一眼；error = 很可能录错，必须人工核对。
# issues（字符串列表）保持不变供现有界面 / 勾选逻辑使用；issue_details 是带级别的同一批问题。
ISSUE_LEVELS = ("info", "warn", "error")


# 最近一次 build() 的过滤统计，供界面写日志（build 的 print 在 pythonw 下看不到）
LAST_BUILD_STATS: dict = {}


def _issue(level: str, code: str, text: str) -> dict:
    return {"level": level, "code": code, "text": text}


def build(preflight_dir: Path | str = DEFAULT_PREFLIGHT_DIR,
          out_path: Path | str = DEFAULT_OUT, infer_units: bool = True,
          infer_arabic: bool = True,
          extraction_root: Path | str = DEFAULT_EXTRACTION_ROOT,
          reference_root: Path | str | None = None,
          company_id: int | str | None = None,
          stock_rules: list[dict] | None = None,
          period: str | None = None,
          target_month: str | None = None,
          check_qr: bool = True,
          qr_cache_path: Path | str | None = None,
          invoice_root: Path | str | None = None,
          company_vat: str | None = None,
          use_cost_center: bool = True) -> dict:
    """读全部预检报告，写录入数据，返回 {发票号: entry}。

    infer_units=True 时，对票面没写单位的行调用模型判断单位（失败只记日志，不阻断）。
    check_qr=True 时，解 PDF 上的 ZATCA 二维码与识别结果交叉核对（只记 issue，不阻断、不改值）。
    """
    preflight_dir = Path(preflight_dir)
    out_path = Path(out_path)
    extraction_root = Path(extraction_root)
    # N15：本公司 VAT（区分卖方与我方）用当前公司配置，没有内置值
    our_vat = str(company_vat or "").strip() or current_company_vat()
    # N12：只收当前发票路径里的票（识别产物按公司汇总，不区分路径；不过滤会把旧路径的票也带进来）
    scope = None
    if invoice_root and str(invoice_root).strip():
        scope = os.path.normcase(os.path.abspath(str(invoice_root)))

    # 用户习惯（HARD-RULES / HANDOFF）：录完就把 PDF 改名为 `PUR-编号=日期=票号.pdf`。
    # 改名不改内容 → 按内容哈希找到这张票在当前路径里的文件：已改名 = 已录，不进表格；
    # 当前路径里找不到 = 不属于本路径，也不进表格（N12）；未改名 = 待录，source_pdf 用它现在的真实路径。
    marked = re.compile(r"^[^=]*PUR-\d{4}-\d{4,}=\d{3,4}=.+$", re.IGNORECASE)
    files_by_sha: dict[str, list[Path]] | None = None
    if scope is not None and Path(str(invoice_root)).is_dir():
        from ..recognition_ledger import _file_sha
        files_by_sha = {}
        # 用原始路径遍历（scope 是 normcase 后的小写串，只用来比较；拿它遍历会把 source_pdf 写成小写）
        for pdf in Path(str(invoice_root)).rglob("*.pdf"):
            if "corrected" in pdf.parts:
                continue
            try:
                files_by_sha.setdefault(_file_sha(pdf), []).append(pdf)
            except OSError:
                continue
    skipped_entered: list[str] = []
    skipped_outside = 0
    NEXT_CODES.clear()
    unit_failures: list[str] = []          # 单位推断调用失败（原来只 print，pythonw 下没人看得到）
    unit_missing: dict[str, int] = {}      # 推断后仍缺单位的行数

    def _in_scope(source: object) -> bool:
        if scope is None:
            return True
        if not source:
            return False
        path = os.path.normcase(os.path.abspath(str(source)))
        return path == scope or path.startswith(scope.rstrip("\\/") + os.sep)
    rows: dict[str, dict] = {}
    payloads: list[dict] = []

    # 供应商台账：决定每票的「新/老」类型。读不到不影响其它字段，只是全判成新。
    suppliers: list = []
    bundle = None
    try:
        ref_root = Path(reference_root) if reference_root else None
        if ref_root and ref_root.is_dir():
            from ..references import load_references
            bundle = load_references(ref_root)
            suppliers = bundle.suppliers
    except Exception:
        suppliers = []
        bundle = None

    # 来源一：历史预检报告（老流程，仅兼容老数据）。C5：生成它的 phase2b_preflight_all.py
    # 已归档（scripts/_archive），新流程不再产生 PREFLIGHT-*.json；目录里没有文件时这段是空转。
    # 保留是为了老批次的人工核对结果仍能优先生效（见下方"以预检为准"）。
    for path in sorted(preflight_dir.glob("PREFLIGHT-*.json")):
        if "SUMMARY" in path.name:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        payload = data.get("payload") or {}
        if payload.get("invoice_no"):
            payloads.append(payload)

    # 来源二：AI 识别的产出（新流程实际走这条）
    # 识别结果落在 output_root/company-*/phase2ba3-ai/**/*.extraction.json，
    # 和预检目录完全是两个地方，所以必须单独收集，否则表格永远空。
    seen = {str(p.get("invoice_no")) for p in payloads}
    seen_payloads: dict[str, dict] = {str(p.get("invoice_no")): p for p in payloads}
    # 同一张 PDF 可能有多份识别结果（换过模型 / 再次识别）：按修改时间**新的在前**，并按 PDF 内容哈希去重，
    # 保证「再次识别」的新结果覆盖旧结果（2026-11-22 用户要求）。原来按路径排序取第一份，可能拿到旧结果；
    # 再次识别改正了票号时，旧票号的结果还会作为另一张票冒出来。
    def _mtime(p: Path) -> float:
        try:
            return p.stat().st_mtime
        except OSError:
            return 0.0

    seen_sha: set[str] = set()
    for path in sorted(extraction_root.glob("company-*/phase2ba3-ai/**/*.extraction.json"), key=_mtime, reverse=True):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        # 复验（verify-pass）/ 定向复查（recheck）也会写 extraction.json，它们只用于比对，不是数据来源。
        # 2026-11-22 实测：按最新优先时 000094 选中了复验那份（编码 M12-01…，正式识别是无票面编码），口径被换掉。
        fingerprint = _batch_fingerprint(path.parent)
        if is_auxiliary_fingerprint(fingerprint):
            continue
        doc_sha = str((doc.get("candidate") or {}).get("sha256") or "")
        if doc_sha:
            if doc_sha in seen_sha:
                continue
            seen_sha.add(doc_sha)
        payload = _payload_from_extraction(doc)
        if not payload:
            continue
        # N23：复验结论旁注（fast_batch 写在识别结果旁边）。复验不一致 / 票面硬伤 → 必须核对
        review = path.with_name(path.name.replace(".extraction.json", ".review.json"))
        if review.is_file():
            try:
                payload["review"] = json.loads(review.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                pass
            # R-84：模糊票放大复读后与复验一致、被采用 → 用放大复读的结果作数据来源（复验旁注保留）
            use = str((payload.get("review") or {}).get("use_result") or "")
            if use and Path(use).is_file():
                try:
                    adopted = _payload_from_extraction(json.loads(Path(use).read_text(encoding="utf-8")))
                except (OSError, json.JSONDecodeError):
                    adopted = None
                if adopted:
                    adopted["review"] = payload["review"]
                    payload = adopted
        # 补 source_pdf：录入时要按这个路径打开原始 PDF，缺了就报"找不到 PDF"
        # （2026-11-20 用户截图：7 票全部该错误）。extraction.json 本身不含路径，
        # 同目录的 batch.json 里 files[identity]["source"] 才是完整路径。
        payload["source_pdf"] = _source_from_batch(path, doc.get("identity"))
        sha = str((doc.get("candidate") or {}).get("sha256") or "")
        if files_by_sha is not None and sha:
            current = files_by_sha.get(sha) or []
            if not current:
                skipped_outside += 1
                continue
            if any(marked.match(p.stem) for p in current):
                skipped_entered.append(str(payload.get("invoice_no")))
                continue
            payload["source_pdf"] = str(current[0])
        elif not _in_scope(payload["source_pdf"]):
            skipped_outside += 1
            continue
        payload["company_vat"] = our_vat
        payload["source_sha"] = sha
        # 人工核对记录（用户 2026-11-23）：更正过的票面字段以人填的为准，确认过的问题之后降级
        if sha:
            try:
                from . import manual_review
                manual = manual_review.get(sha)
            except Exception:
                manual = {}
            if manual:
                payload["manual"] = manual
                payload["manual_changed"] = manual_review.apply_corrections(payload, manual)
        if not str(payload.get("invoice_no") or "").strip():
            # 识别没读到票号：用文件名里的票号做临时键（只为能在清单里出现），标阻断问题，等人工填
            from .naming_rules import try_parse
            guess = (try_parse(Path(str(payload.get("source_pdf") or "")).stem) or {}).get("invoice_no") or ""
            payload["invoice_no"] = guess or f"无票号-{sha[:6] or Path(str(payload.get('source_pdf') or 'x')).stem}"
            payload["invoice_missing"] = True
        # 同一张票在预检和识别里都有时，以预检为准（人工核对过）
        if str(payload.get("invoice_no")) in seen:
            first = seen_payloads.get(str(payload.get("invoice_no")))
            # 两份不同的 PDF 识别出同一票号：原来后一张悄悄丢掉。现在在保留的那张上标出来，必须人工核对
            if (first is not None and sha and first.get("source_sha") and first.get("source_sha") != sha
                    and payload.get("source_pdf") != first.get("source_pdf")):
                first.setdefault("same_number_files", []).append(Path(str(payload.get("source_pdf") or "")).name)
            continue
        seen_payloads[str(payload.get("invoice_no"))] = payload
        payloads.append(payload)
        # 必须同步登记：同一张票可能有多份 extraction.json（历史批次残留），
        # 不登记会让同一票被处理两遍、白烧单位推断/阿语调用的钱（2026-11-20 实测）。 
        seen.add(str(payload.get("invoice_no")))

    LAST_BUILD_STATS.clear()
    LAST_BUILD_STATS.update(skipped_entered=list(skipped_entered), skipped_outside=skipped_outside)
    if skipped_entered:
        print(f"已改名为 PUR-…（已录）的票不再生成：{len(skipped_entered)} 张 {skipped_entered}", flush=True)
    if skipped_outside:
        print(f"不在当前发票路径里的识别结果已忽略：{skipped_outside} 份", flush=True)

    # 上一次生成的结果：同一张票已分配过的 Code 直接复用，不再吃新号。
    previous: dict[str, list[str]] = {}
    if Path(out_path).is_file():
        try:
            old = json.loads(Path(out_path).read_text(encoding="utf-8"))
            for old_no, old_row in (old or {}).items():
                previous[str(old_no)] = [
                    str((line or {}).get("code") or "") for line in (old_row.get("lines") or [])]
        except (OSError, json.JSONDecodeError):
            previous = {}

    # ZATCA 二维码：按 PDF 内容 SHA 缓存，重复生成不重复解码
    qr_cache: dict | None = None
    qr_file: Path | None = None
    from .. import zatca_qr          # 模块顶层不引重依赖，解码库在用到时才 import
    if check_qr:
        from ..paths import DATA_DIR
        qr_file = Path(qr_cache_path) if qr_cache_path else DATA_DIR / "zatca-qr-cache.json"
        qr_cache = zatca_qr.load_cache(qr_file)
    qr_cache_size = len(qr_cache or {})
    # R-50 补充：二维码 VAT 在台账里有才允许纠正 15 位识别值
    ledger_vats = {v for v in (normalize_vat(getattr(r, "vat", "")) for r in (suppliers or [])) if v}

    for payload in payloads:
        number = payload.get("invoice_no")
        if not number:
            continue
        if thousands_artifact(number, payload.get("source_pdf")):
            # R-72（用户 2026-11-25：票号完全按票面录）：模型给纯数字票号加了千分位（「9,424」），
            # 文件名（用户按票面起的）是 9424 → 去逗号；文件名不能佐证时按识别原样保留
            payload["invoice_no"] = number = str(number).strip().replace(",", "")
        # R-57：识别阶段票号复核过（票号与文件名不一致 → 重读票面）。重读结果与文件名一致
        # = 首次识别读错，按票面更正；这是重新读票面得到的值，不是拿文件名补写。
        no_check = (payload.get("review") or {}).get("invoice_no_check") or {}
        if (no_check.get("verdict") == "filename_ok" and no_check.get("face")
                and norm_invoice_no(no_check.get("recognized")) == norm_invoice_no(number)):
            print(f"{number}: 票号按票面复核更正为 {no_check['face']}", flush=True)
            payload["invoice_no"] = number = str(no_check["face"]).strip()
        # R-116：两次读票面都是同一个票号、只是文件名写错 → 以票面为准，直接把文件名改成票面票号
        if (no_check.get("verdict") == "filename_wrong" and no_check.get("face")
                and norm_invoice_no(no_check.get("face")) == norm_invoice_no(number)):
            renamed = rename_to_face(payload.get("source_pdf"), no_check.get("filename"), no_check.get("face"))
            if renamed:
                print(f"{number}: 文件名按票面改为 {Path(renamed).name}", flush=True)
                payload["source_pdf"] = renamed
                no_check = dict(no_check, verdict="renamed")
            elif already_face_named(payload.get("source_pdf"), no_check.get("face")):
                # R-119：上一次生成已经改过名，识别记录里的结论还是 filename_wrong，不能再拦
                no_check = dict(no_check, verdict="renamed")
        # R-122（用户 2026-12-07）：识别票号已认定读错、文件名里有票号 → 直接用文件名的票号
        from_name = filename_fallback_no(number, payload.get("source_pdf"), no_check)
        if from_name:
            print(f"{number}: 识别票号疑似读错，按文件名改为 {from_name}", flush=True)
            no_check = dict(no_check, verdict="filename_used", recognized=number, filename=from_name)
            payload["invoice_no"] = number = from_name
        # VAT 先规整（阿拉伯数字 / 空格），否则台账按 VAT 对不上（B2）
        for vat_key in ("supplier_vat", "supplier_vat_number"):
            if payload.get(vat_key):
                payload[vat_key] = normalize_vat(payload[vat_key])
        # 先解 ZATCA 二维码：若识别出的供应商 VAT 格式不合规（如 14 位），在匹配供应商台账前按二维码 15 位纠偏
        qr = None
        qr_vat_note = ""
        if qr_cache is not None:
            try:
                qr = zatca_qr.check(
                    payload.get("source_pdf"),
                    supplier_vat=payload.get("supplier_vat") or payload.get("supplier_vat_number"),
                    invoice_total=payload.get("invoice_total"), vat_amount=payload.get("vat_amount"),
                    invoice_date=payload.get("invoice_date"), company_vat=our_vat, cache=qr_cache)
                raw_vat = payload.get("supplier_vat") or payload.get("supplier_vat_number")
                fixed_vat, qr_vat_note = resolve_vat_with_qr(raw_vat, qr, company_vat=our_vat,
                                                             ledger_vats=ledger_vats)
                if qr_vat_note:
                    print(f"{number}: {qr_vat_note}", flush=True)
                    payload["supplier_vat"] = fixed_vat
                    payload["supplier_vat_number"] = fixed_vat
                    if isinstance(payload.get("supplier_details"), dict):
                        payload["supplier_details"]["supplier_vat"] = fixed_vat
                    # 纠偏后重算二维码差异，避免仍报「二维码VAT不符」
                    qr = zatca_qr.check(
                        payload.get("source_pdf"),
                        supplier_vat=fixed_vat,
                        invoice_total=payload.get("invoice_total"), vat_amount=payload.get("vat_amount"),
                        invoice_date=payload.get("invoice_date"), company_vat=our_vat, cache=qr_cache)
                for item in qr["mismatches"]:
                    print(f"{number}: {item['label']}（二维码 {item['qr']} / 识别 {item['recognized']}）"
                          + (f" {item['note']}" if item["note"] else ""), flush=True)
            except Exception as exc:
                print(f"{number}: 二维码核对跳过（{type(exc).__name__}: {exc}）", flush=True)
                qr = None
        # 按 VAT → 精确名称 → 名称包含 匹配台账，供 _supplier_status 判定新/老
        if suppliers:
            try:
                from ..references import best_match
                result = best_match(payload, suppliers)
                payload["matching"] = {"supplier": result.status}
                if result.status == "exact":
                    payload["supplier_account"] = result.code
                elif result.status == "candidate":
                    payload["supplier_candidates"] = [result.code]
                elif result.status == "ambiguous":
                    payload["supplier_candidates"] = list(result.candidates or ())
            except Exception:
                pass
        # R-123：要当新供应商建档前，先查有没有 VAT 只差 1~2 位的老供应商（防读错 VAT 重复建档）
        new_supplier_note = ""
        new_supplier_block = ""
        if (suppliers and not str(payload.get("supplier_account") or "").strip()
                and (payload.get("matching") or {}).get("supplier") not in ("exact", "ambiguous", "manual")):
            details = payload.get("supplier_details")
            details = details if isinstance(details, dict) else {}
            face_names = [payload.get("supplier_name"), payload.get("supplier_name_en"),
                          details.get("supplier_name_en"), details.get("supplier_name_arabic")]
            qr_seller = str(((qr.get("fields") or {}).get("seller_vat") or "") if isinstance(qr, dict) else "")
            action, code, text = near_vat_supplier_gate(
                payload.get("supplier_vat") or payload.get("supplier_vat_number"), face_names, suppliers, qr_seller)
            if action == "use":
                payload["supplier_account"] = code
                payload["matching"] = {"supplier": "near_vat"}
                new_supplier_note = text
            elif action == "block":
                new_supplier_block = text
            if text:
                print(f"{number}: {text}", flush=True)
        built_lines = _lines(payload)
        # 扣减行不录、金额摊到其他行（用户 2026-11-23）；先去掉再发号，免得白吃编号
        built_lines, deductions = drop_deduction_lines(built_lines)
        if deductions:
            print(f"{number}: 扣减行不录 {deductions}", flush=True)
        # R-128：票面编码带 # / 空格或同票重复 → 清空，下面 _assign_codes 自动发号
        code_note = drop_unusable_codes(built_lines)
        if code_note:
            print(f"{number}: {code_note}", flush=True)
        # 先按原分组发号（发号规则挂在原分组上），再把禁用组换成替代组。
        # 顺序反了会丢掉原分组信息，该发的号不发（2026-11-20 发现）。
        # 复用上一次给这张票分配过的号，避免每生成一次就白吃一批编号。
        previous_codes = previous.get(number) or []
        built_lines = _apply_code_overrides(built_lines, number)
        built_lines = _assign_codes(built_lines, stock_rules,
                                    company_id=company_id, reuse=previous_codes, invoice=str(number))
        built_lines = _normalize_groups(built_lines, stock_rules)
        # 科目按明细分组到台账里选，不再固定 L00297（2026-11-20 用户要求）
        if bundle is not None:
            if not str(payload.get("purchase_account") or "").strip():
                account = _pick_purchase_account(bundle.purchase_accounts, built_lines)
                if account:
                    payload["purchase_account"] = account
            if use_cost_center and not str(payload.get("cost_center") or "").strip():
                center = _pick_cost_center(payload.get("source_pdf"), bundle.cost_centers)
                if center:
                    payload["cost_center"] = center
        # N25：「87,900」这类只有逗号的金额可能是千分位，也可能是小数点（实测 9210075892：87,900 + 13,185 = 101,085，
        # 明细合计 87.90 → 逗号是小数点）。按明细合计判定后统一成标准小数，免得金额勾稽 / 恒等式 / 对账全读错。
        comma_note = normalize_comma_amounts(payload, built_lines)
        # 折扣票自动闭合：折前小计 + VAT ≠ 含税，但 (含税 - VAT) 满足 15% 税率 → 改用折后净额，再由 reconcile_amounts 摊到明细单价
        discount_note = reconcile_discount_net(payload)
        if not discount_note:
            # R-124：票面税前已是折后金额（恒等式成立）、明细是折前单价，差额正好是票面印的折扣
            discount_note = printed_discount_note(built_lines, payload.get("amount_before_tax"),
                                                  payload.get("discount_total"))
        if discount_note:
            print(f"{number}: {discount_note}", flush=True)
        # R-121：整票只有一行、没印数量和单价（月度服务费等）→ 数量 1、单价 = 票面税前
        single_note = fill_single_lump_line(built_lines, payload.get("amount_before_tax"))
        if single_note:
            print(f"{number}: {single_note}", flush=True)
        # 票面总额是权威值；明细合计差几分钱时按单价小数位反算，避免带着差额录进 ERP
        # R-115：差额大只在有扣减行（R-62 摊到其余行）或折扣票时才微调；说不出原因的大差额明细原样录
        built_lines, reconciled = reconcile_amounts(built_lines, payload.get("amount_before_tax"),
                                                    adjust_large=bool(deductions or discount_note))
        if reconciled:
            print(f"{number}: 金额反算 {reconciled}", flush=True)
        # 有行缺数量 / 单价：明细本身不完整，不能录（Delta-DEMO-INV-09 实测差 310 无提示）。
        # R-115：明细完整、只是合计和票面税前不符，不在这里拦（上面 reconciled 已提示），留给检查 / 发布
        lines_gap = ""
        net_face = _dec(payload.get("amount_before_tax"))
        incomplete = any(_dec(l.get("quantity")) is None or _dec(l.get("unit_price")) is None
                         or (_dec(l.get("quantity")) or 0) <= 0 for l in built_lines)
        if net_face is not None and net_face > 0 and built_lines and incomplete:
            try:
                line_sum = sum(((_dec(l.get("quantity")) or Decimal(0)) * (_dec(l.get("unit_price")) or Decimal(0))
                                for l in built_lines), Decimal(0))
                if abs(line_sum - net_face) > Decimal("0.01"):
                    lines_gap = f"明细合计 {line_sum.quantize(Decimal('0.01'))} 与票面税前 {net_face} 不一致，且无法自动微调（可能有行缺数量或单价）"
            except Exception:
                lines_gap = ""
        if infer_units:
            try:
                from . import units
                # 凭据按公司 id 存：传当前账套，不再依赖模块里写死的 "2"（A6）
                # 先查单位登记表（用户 2026-11-23），查不到才问模型；票面印的单位会登记下来
                filled = units.fill(built_lines, company=str(company_id or ""), invoice=str(number))
                if filled:
                    print(f"{number}: 模型推断单位 第 {filled} 行", flush=True)
            except Exception as exc:
                print(f"{number}: 单位推断跳过（{type(exc).__name__}: {exc}）", flush=True)
                unit_failures.append(f"{number}: {type(exc).__name__}: {str(exc)[:80]}")
        missing_unit = sum(1 for line in built_lines if not str(line.get("unit") or "").strip())
        if missing_unit:
            unit_missing[number] = missing_unit
        details = dict(payload.get("supplier_details") or {})
        # 门牌、附加号、邮编、CR 号、VAT 只收普通数字（ERP 英文框，阿拉伯数字会存成乱码，2026-12-05 排查）
        for field in ("building_number", "additional_number", "postal_code", "supplier_other_id", "supplier_vat"):
            if details.get(field):
                details[field] = ascii_digits(details[field]).strip()
        if details and infer_arabic:
            try:
                from . import arabic
                details, arabic_missing = arabic.fill(details, company=str(company_id or ""))
            except Exception as exc:
                print(f"{number}: 阿语补全跳过（{type(exc).__name__}: {exc}）", flush=True)
                arabic_missing = []
        else:
            arabic_missing = []
        dates = _apply_dates(payload, period, target_month)
        supplier_vat = payload.get("supplier_vat") or payload.get("supplier_vat_number")
        review_diff = list((payload.get("review") or {}).get("diff") or [])
        if qr_vat_note and review_diff:
            # 供应商 VAT 已按 ZATCA 二维码纠偏为合法 15 位时，移除仅针对供应商 VAT 的复验差异
            review_diff = [d for d in review_diff if not str(d).startswith("供应商VAT")]
        details_list = (
            [_issue("warn", "recognition", str(i.get("field") or "识别问题")) for i in payload.get("issues") or []]
            # 用户 2026-11-23：认准票面总金额，明细已微调贴合票面；差得多时提示核对（不阻止录入）
            + ([_issue("warn" if reconciled.startswith(("差额较大", "明细合计与票面税前不符")) else "info",
                       "amount_reconciled",
                       reconciled if reconciled.startswith(("差额较大", "明细合计与票面税前不符")) else "金额已反算")]
               if reconciled else [])
            + ([_issue("info", "comma_decimal", comma_note)] if comma_note else [])
            + ([_issue("warn", "discount_reconciled", discount_note)] if discount_note else [])
            + ([_issue("info", "qr_vat_fixed", qr_vat_note)] if qr_vat_note else [])
            + ([_issue("error", "lines_vs_net", lines_gap)] if lines_gap else [])
            + ([_issue("warn", "single_line_filled", single_note)] if single_note else [])
            + ([_issue("info", "code_reassigned", code_note)] if code_note else [])
            + ([_issue("info", "deduction_dropped",
                       "扣减行不录（金额已摊到其他行）：" + "；".join(deductions))] if deductions else [])
            # 发票年份明显不合理 → 期间、VAT 申报期全错，必须核对（自动模式下会阻止录入）
            + ([_issue("error", "date_sanity", warning)]
               if (warning := _date_sanity(payload.get("invoice_date"))) else [])
            # 二维码不符降为建议核对（2026-11-22 用户确认）：实测 2079363R 是供应商二维码写错、
            # 票面与识别一致；以票面识别为准，只提示不阻止录入（R-50 只核对、不覆盖）
            + [_issue("warn", "qr_mismatch", item["label"]) for item in (qr or {}).get("mismatches") or []]
            # R-115（用户 2026-12-07）：票面合计对不对得上放到检查 / 发布环节，录票阶段只提示不拦
            + ([_issue("warn", "amount_identity", text)]
               if (text := amount_identity_issue(payload.get("amount_before_tax"), payload.get("vat_amount"),
                                                 payload.get("invoice_total"))) else [])
            + ([_issue("error", "vat_format", text)] if (text := vat_format_issue(supplier_vat)) else [])
            + ([_issue("warn", "near_vat_supplier", new_supplier_note)] if new_supplier_note else [])
            + ([_issue("error", "near_vat_supplier", new_supplier_block)] if new_supplier_block else [])
            # R-57：票号必须与票面一致。复核过就按复核结论；没复核过而文件名不一致 → 必须核对
            + ([_issue(level, "invoice_vs_filename", text)]
               if no_check and (pair := invoice_no_check_issue(no_check, number)) and (level := pair[0])
               and (text := pair[1]) else [])
            + ([_issue("error", "invoice_vs_filename", text)]
               if not no_check and (text := invoice_filename_issue(number, payload.get("source_pdf"))) else [])
            # N23：复验（R-48）结论原来没人读；不一致 = 两次独立读取结果不同，必须人工核对
            + ([_issue("error", "verify_disagree", "复验不一致：" + "；".join(map(str, review_diff))[:120])]
               if review_diff and (payload.get("review") or {}).get("agree") is False else [])
            + ([_issue("error", "ticket_issue", "票面问题：" + str((payload.get("review") or {}).get("ticket_issue")))]
               if (payload.get("review") or {}).get("ticket_issue") else [])
            + ([_issue("error", "invoice_missing",
                       f"识别没读到票号（暂按文件名记为 {number}）：请打开发票核对，在「修改票面信息」里填票面票号")]
               if payload.get("invoice_missing") else [])
            + ([_issue("error", "same_number",
                       "另有文件识别出同一票号：" + "、".join(payload["same_number_files"][:3])
                       + "。请核对是否同一张票重复，或其中一张票号读错")]
               if payload.get("same_number_files") else [])
        )
        manual = payload.get("manual") or {}
        if payload.get("manual_changed"):
            details_list.append(_issue("info", "manual_corrected",
                                       "人工更正：" + "、".join(payload["manual_changed"])))
        if manual:
            from . import manual_review
            details_list = manual_review.downgrade_confirmed(details_list, manual)
        for item in details_list:
            if item["code"] in ("amount_identity", "vat_format", "invoice_vs_filename"):
                print(f"{number}: {item['text']}", flush=True)
        rows[number] = {
            "invoice_no": number,
            "supplier_account": payload.get("supplier_account"),
            "supplier_candidates": payload.get("supplier_candidates") or [],
            "supplier_name": payload.get("supplier_name"),
            # 识别结果用的键是 supplier_vat_number，录入数据用的是 supplier_vat。
            # 原来只读 supplier_vat，导致 7 票 VAT 全 null（2026-11-20 实测）。
            "supplier_vat": supplier_vat,
            "supplier_details": details,
            "arabic_missing": arabic_missing,
            "supplier_status": _supplier_status(payload),
            "invoice_date": payload.get("invoice_date"),
            "supply_date": dates.get("supply_date") or payload.get("supply_date"),
            "voucher_date": dates.get("voucher_date"),
            "effective_date": dates.get("effective_date"),
            "due_date": dates.get("due_date"),
            "invoice_total": payload.get("invoice_total"),
            "amount_before_tax": payload.get("amount_before_tax"),
            # 单票核对抽屉要用税额做勾稽；新流程没有预检文件，只能从这里拿
            "vat_amount": payload.get("vat_amount"),
            "purchase_account": payload.get("purchase_account"),
            # 申报参数「录票时选择 Cost Center Account」取消勾选：不填、录票时整步跳过（用户 2026-11-24）
            "cost_center": payload.get("cost_center") if use_cost_center else "",
            "skip_cost_center": not use_cost_center,
            "source_pdf": payload.get("source_pdf"),
            # PDF 内容指纹：单票核对抽屉的「确认 / 更正 / 单独重新识别」都按它记（改名不影响）
            "source_sha": payload.get("source_sha") or "",
            "manual": bool(manual),
            "lines": built_lines,
            "recognized": bool(payload.get("recognized")),
            "amount_reconciled": reconciled,
            # 二维码只做核对：status/decoder/二维码字段/不一致明细，供单票核对抽屉查看
            "qr_check": qr,
            # 字符串列表（顺序、内容与旧版一致，再追加新检查），界面勾选逻辑不变
            "issues": [item["text"] for item in details_list],
            "issue_details": details_list,
        }
    if qr_cache is not None and qr_file is not None and len(qr_cache) != qr_cache_size:
        from ..paths import atomic_write_text
        atomic_write_text(qr_file, json.dumps(qr_cache, ensure_ascii=False, indent=1))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    # E 盘 exFAT 上覆盖已存在文件用 Path.write_text 会 Permission denied，
    # 也就是"第一次生成成功、第二次再生成就失败"（2026-11-20 实测）。
    from ..paths import atomic_write_text
    LAST_BUILD_STATS.update(unit_failures=list(unit_failures), unit_missing=dict(unit_missing),
                            next_codes=next_codes_for(stock_rules, company_id))
    atomic_write_text(out_path, json.dumps(rows, ensure_ascii=False, indent=2))
    return rows


def load(out_path: Path | str = DEFAULT_OUT) -> dict:
    path = Path(out_path)
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}

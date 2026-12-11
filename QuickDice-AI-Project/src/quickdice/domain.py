"""Pure domain types and deterministic financial/date rules."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from enum import StrEnum
import re


class Period(StrEnum):
    MONTHLY = "月报"
    QUARTERLY = "季报"
    FOUR_MONTHLY = "每四个月"
    HALF_YEARLY = "半年报"
    YEARLY = "年报"


# 用户 2026-12-05：界面上申报周期按「1~12 个月」选，不再显示「月报 / 季报」这些名称。
# 存储值不变：1/3/4/6/12 个月仍存原来的名称（已有配置和各处判断照用）；其余存「N个月」。
# 日期规则只认月报（跨月票凭证日期改成目标月 1 号），其余周期不改日期，与原来季报、半年报一致。
_PERIOD_BY_MONTHS = {1: Period.MONTHLY.value, 3: Period.QUARTERLY.value, 4: Period.FOUR_MONTHLY.value,
                     6: Period.HALF_YEARLY.value, 12: Period.YEARLY.value}


def period_from_months(months: int) -> str:
    """1~12 → 配置里存的申报周期值。"""
    months = int(months)
    if not 1 <= months <= 12:
        raise ValueError("申报周期须为 1~12 个月")
    return _PERIOD_BY_MONTHS.get(months, f"{months}个月")


def period_months(value: str) -> int:
    """配置里存的申报周期值 → 月数；认不出返回 1（按月报）。"""
    for months, name in _PERIOD_BY_MONTHS.items():
        if str(value) == name:
            return months
    hit = re.fullmatch(r"\s*(\d{1,2})\s*个月\s*", str(value or ""))
    return int(hit[1]) if hit and 1 <= int(hit[1]) <= 12 else 1


def is_valid_period(value: str) -> bool:
    if str(value) in _PERIOD_BY_MONTHS.values():
        return True
    hit = re.fullmatch(r"(\d{1,2})个月", str(value or ""))
    return bool(hit) and 1 <= int(hit[1]) <= 12


DEFAULT_GROUPS = (
    "Goods", "Services", "Rental Services", "Technical Services",
    "Project Support Services", "Equipments Spare Parts", "Goods2", "Material",
)


@dataclass
class CompanyConfig:
    invoice_root: str = ""
    reference_root: str = ""
    output_root: str = ""
    template_path: str = ""
    period: str = Period.MONTHLY.value
    target_month: str = field(default_factory=lambda: date.today().strftime("%Y-%m"))
    # Reserved for phase 2; unsupported rules cannot silently take effect.
    custom_date_rules: dict = field(default_factory=dict)
    # 本公司自己的名称与 VAT：识别票面时用来区分「卖方（供应商）」和「买方（我方）」，
    # 模型把买卖双方串了会让供应商 VAT 填成本公司的号（2026-11-21 实测）。
    company_name: str = ""
    company_vat: str = ""
    # 一次性授权 AI 识别（2026-11-22 用户要求）：勾选后点「AI 识别」不再每批弹「是否授权本批次」，
    # 面向客户全自动时用；不勾时仍每批确认（费用闸门）。
    auto_authorize_recognition: bool = False
    # 录票时是否选 Cost Center Account（用户 2026-11-24：有的同事不选成本中心，文件夹名不是项目号）。
    # 取消勾选后录票整步跳过成本中心
    use_cost_center: bool = True
    # 录票顺序（用户 2026-11-25）：待录发票列表按名称升序（False，A→Z）或降序（True），录票按列表从上到下
    entry_order_desc: bool = False

    def validate(self) -> None:
        if not is_valid_period(self.period):
            raise ValueError(f"申报周期无效：{self.period!r}（须为 1~12 个月）")
        if not re.fullmatch(r"\d{4}-\d{2}", self.target_month):
            raise ValueError("目标月份须为 YYYY-MM")
        date.fromisoformat(self.target_month + "-01")
        if self.custom_date_rules:
            raise ValueError("公司自定义日期规则尚未实现，请使用第一阶段默认规则")


@dataclass(frozen=True)
class Dates:
    voucher_date: date
    invoice_date: date
    supply_date: date
    effective_date: date
    due_date: date

    def to_dict(self) -> dict[str, str]:
        return {key: value.isoformat() for key, value in asdict(self).items()}


def apply_dates(invoice_date: date, period: str, target_month: str) -> Dates:
    config = CompanyConfig(period=period, target_month=target_month)
    config.validate()
    target = date.fromisoformat(target_month + "-01")
    cross_month = (invoice_date.year, invoice_date.month) != (target.year, target.month)
    changed = target if period == Period.MONTHLY and cross_month else invoice_date
    return Dates(changed, invoice_date, changed, invoice_date, invoice_date)


@dataclass(frozen=True)
class StockRule:
    name: str
    enabled: bool = True
    replacement: str = ""
    start_code: str = ""

    def validate(self) -> None:
        if not self.name.strip():
            raise ValueError("Stock Group 名称不能为空")
        if not self.enabled:
            if not self.replacement.strip() or self.replacement == self.name:
                raise ValueError(f"{self.name}: 禁用后必须指定不同的替代 Stock Group")
            split_code(self.start_code)


def split_code(code: str) -> tuple[str, int, int]:
    match = re.fullmatch(r"([A-Za-z_-]*)([0-9]+)", code.strip())
    if not match:
        raise ValueError("GSCode 起始编号须为数字或英文前缀加数字，例如 0001 / GS0001")
    digits = match.group(2)
    return match.group(1), int(digits), len(digits)


def increment_code(start: str, offset: int) -> str:
    prefix, value, width = split_code(start)
    return f"{prefix}{value + offset:0{width}d}"


@dataclass(frozen=True)
class InvoiceItem:
    description: str
    uom: int | float | str
    unit_price: Decimal
    unit: str
    quantity: Decimal
    stock_group: str = "Goods"
    code: str = ""

    def validate(self) -> None:
        if not self.description.strip():
            raise ValueError("Description 不能为空")
        if self.description.strip().casefold() in {"description", "备注", "note", "slno"}:
            raise ValueError("标题/备注行不能作为商品数据")
        try:
            price, quantity = Decimal(str(self.unit_price)), Decimal(str(self.quantity))
        except InvalidOperation as exc:
            raise ValueError("单价/数量必须为数值") from exc
        if not price.is_finite() or not quantity.is_finite() or price < 0 or quantity <= 0:
            raise ValueError("单价须非负、数量须大于零且必须为有限数值")
        if not str(self.uom).strip() or not self.unit.strip():
            raise ValueError("UoM 和 Unit 不能为空")


class TaskStatus(StrEnum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    ERROR = "ERROR"
    RECOVERING = "RECOVERING"
    PAUSED = "PAUSED"
    DUPLICATE = "DUPLICATE"
    SIMULATED = "SIMULATED"


STATUS_LABELS = {
    "QUEUED": "待模拟", "RUNNING": "模拟中", "ERROR": "模拟异常",
    "RECOVERING": "模拟恢复中", "PAUSED": "已暂停/待复核",
    "DUPLICATE": "重复文件/待复核", "SIMULATED": "模拟完成",
}

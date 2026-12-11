"""用户配置持久化（所有路径由用户自由选择，不固定盘符）。"""
from __future__ import annotations

import base64
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path

from .paths import DEFAULT_CONFIG_DIR, DEFAULT_OUTPUT_DIR, DEFAULT_REUSE_PROJECT, atomic_write_text


@dataclass
class InspectConfig:
    """桌面端与核对任务共用配置。"""

    # 目录设置：首次安装全部空白，由用户在界面选择（2026-12-03 用户要求，客户版）
    invoices_dir: str = ""
    reference_dir: str = ""
    output_dir: str = ""  # 留空 = 程序自己的 output 文件夹
    reuse_project_dir: str = ""  # 留空 = 自动找同一文件夹里的录票程序
    extraction_dir: str = ""  # 留空 = 沿用录票公司设置里的输出目录，不写死盘符
    company_name: str = ""
    company_vat: str = ""

    # 业务规则参数
    target_month: str = ""  # 如 2026-10；留空则不做跨月调整
    reporting_period: str = "monthly"  # monthly / quarterly / yearly
    voucher_prefix: str = ""  # 文件名只有后缀数字时自动补全的前缀；留空 = 不补全（不猜年份）

    # 运行模式与容错参数
    mode: str = "audit_only"  # audit_only（仅核对出报告） / audit_and_fix（核对并自动纠错）
    erp_user_id: str = ""  # 可选：ERP 掉线退回登录页时自动重登用的 User ID
    erp_password: str = ""  # 可选：ERP 掉线退回登录页时自动重登用的 Password
    auto_fix_lines: bool = True  # 明细有错时是否自动清空重传
    max_line_retries: int = 3  # 明细重传最多 3 次，失败登记并保存返回
    max_refresh_retries: int = 15  # 表单空白/断库时 Show Records 最多刷新 15 次
    amount_loose_tolerance: float = 10.0  # Amount 合计宽松容差（要求不高，别差太大就行）
    vat_total_tolerance: float = 0.01  # VAT 与 Total 对准票面的容差
    check_cost_center: bool = True  # 有表且文件夹匹配时核对，否则自动跳过
    # 限定修正：非空时只修列出的字段（cost_center / voucher_date / invoice_date / supply_date /
    # effective_date / due_date / attachment），明细、供应商、发票号等其余差异只记录不改
    fix_only: list[str] = field(default_factory=list)

    # 界面记忆
    last_selected_invoices: list[str] = field(default_factory=list)

    def resolved_output_dir(self) -> Path:
        raw = (self.output_dir or "").strip()
        return Path(raw) if raw else DEFAULT_OUTPUT_DIR

    def resolved_reuse_project(self) -> Path:
        raw = (self.reuse_project_dir or "").strip()
        return Path(raw) if raw else DEFAULT_REUSE_PROJECT


SECRET_MARK = "dpapi:"


def _protect(text: str) -> str:
    """用 Windows 自带的加密（只有本机当前用户能解开）。加密不了就不存，绝不落明文。"""
    if not text:
        return ""
    try:
        import win32crypt

        return SECRET_MARK + base64.b64encode(win32crypt.CryptProtectData(text.encode("utf-8"), None, None, None, None, 0)).decode()
    except Exception:
        return ""


def _unprotect(text: str) -> str:
    if not text.startswith(SECRET_MARK):
        return text  # 旧版本存的明文
    try:
        import win32crypt

        return win32crypt.CryptUnprotectData(base64.b64decode(text[len(SECRET_MARK):]), None, None, None, 0)[1].decode("utf-8")
    except Exception:
        return ""  # 换了电脑或换了 Windows 用户，需要重新填


def config_file(base_dir: Path | None = None) -> Path:
    root = base_dir or DEFAULT_CONFIG_DIR
    return Path(root) / "inspect-config.json"


def load_config(base_dir: Path | None = None) -> InspectConfig:
    path = config_file(base_dir)
    if not path.is_file():
        return InspectConfig()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return InspectConfig()
    if not isinstance(raw, dict):
        return InspectConfig()
    valid = {k: v for k, v in raw.items() if k in InspectConfig.__dataclass_fields__}
    stored = str(valid.get("erp_password") or "")
    cfg = InspectConfig(**valid)
    cfg.erp_password = _unprotect(stored)
    if stored and not stored.startswith(SECRET_MARK) and _protect(stored):
        save_config(cfg, base_dir)  # 旧配置里的明文密码：读到就换成加密的
    return cfg


def save_config(cfg: InspectConfig, base_dir: Path | None = None) -> Path:
    path = config_file(base_dir)
    data = {**asdict(cfg), "erp_password": _protect(cfg.erp_password)}
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2))
    return path

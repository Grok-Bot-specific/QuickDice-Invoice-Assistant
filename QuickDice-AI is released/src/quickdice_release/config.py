"""用户配置持久化（所有路径由用户自由选择，不固定盘符；单模式发布）。"""
from __future__ import annotations

import base64
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path

from .paths import (
    DEFAULT_CONFIG_DIR,
    DEFAULT_INSPECT_PROJECT,
    DEFAULT_OUTPUT_DIR,
    DEFAULT_REUSE_PROJECT,
    atomic_write_text,
)


@dataclass
class ReleaseConfig:
    """桌面端与发布任务共用配置。"""

    # 目录设置：首次安装全部空白，由用户在界面选择（2026-12-03 用户要求，客户版）
    invoices_dir: str = ""
    reference_dir: str = ""
    output_dir: str = ""  # 留空 = 程序自己的 output 文件夹
    reuse_project_dir: str = ""  # 留空 = 自动找同一文件夹里的录票程序
    inspect_project_dir: str = ""

    # 业务规则参数
    target_month: str = ""  # 如 2026-10；留空则不做跨月调整
    reporting_period: str = "monthly"  # monthly / quarterly / yearly
    voucher_prefix: str = ""  # 文件名只有后缀数字时自动补全的前缀；留空 = 不补全（不猜年份）

    # ERP 与视图选项
    erp_user_id: str = ""  # 可选：ERP 掉线退回登录页时自动重登用的 User ID
    erp_password: str = ""  # 可选：ERP 掉线退回登录页时自动重登用的 Password
    max_refresh_retries: int = 15  # 表单空白/断库时 Show Records 最多刷新 15 次
    check_cost_center: bool = True  # 有表且文件夹匹配时核对，否则自动跳过
    minimize_ribbon: bool = False  # 可选：开工时点击右上角 Minimize the Ribbon 增大表单区
    widen_voucher_col: bool = True  # 可选：拉宽 PurchaseVoucherNo 列防凭证号被遮挡
    # 「全选未发布」时是否重核上次已判「核对不通过-未发布」的票（每张约 1.5 分钟）。
    # 关掉可省时间：这些票已写进报告，等 ERP 数据改正后再单独打开重核。
    recheck_blocked: bool = True

    # 界面记忆
    last_selected_invoices: list[str] = field(default_factory=list)

    def resolved_output_dir(self) -> Path:
        raw = (self.output_dir or "").strip()
        return Path(raw) if raw else DEFAULT_OUTPUT_DIR

    def resolved_reuse_project(self) -> Path:
        raw = (self.reuse_project_dir or "").strip()
        return Path(raw) if raw else DEFAULT_REUSE_PROJECT

    def resolved_inspect_project(self) -> Path:
        raw = (self.inspect_project_dir or "").strip()
        return Path(raw) if raw else DEFAULT_INSPECT_PROJECT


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
    return Path(root) / "release-config.json"


def load_config(base_dir: Path | None = None) -> ReleaseConfig:
    path = config_file(base_dir)
    if not path.is_file():
        return ReleaseConfig()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ReleaseConfig()
    if not isinstance(raw, dict):
        return ReleaseConfig()
    valid = {k: v for k, v in raw.items() if k in ReleaseConfig.__dataclass_fields__}
    stored = str(valid.get("erp_password") or "")
    cfg = ReleaseConfig(**valid)
    cfg.erp_password = _unprotect(stored)
    if stored and not stored.startswith(SECRET_MARK) and _protect(stored):
        save_config(cfg, base_dir)  # 旧配置里的明文密码：读到就换成加密的
    return cfg


def save_config(cfg: ReleaseConfig, base_dir: Path | None = None) -> Path:
    path = config_file(base_dir)
    data = {**asdict(cfg), "erp_password": _protect(cfg.erp_password)}
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2))
    return path

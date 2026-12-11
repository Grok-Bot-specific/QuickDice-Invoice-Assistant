"""Single source for the light desktop design system in Qt logical pixels."""
from dataclasses import asdict, dataclass

@dataclass(frozen=True)
class DesignTokens:
    """统一浅色现代蓝灰（Slate Blue）设计令牌，与 QuickDice-AI-inspect 保持一致。"""

    background: str = "#F5F7FA"        # 浅灰蓝工作台底色
    surface: str = "#FFFFFF"           # 纯白卡面
    primary: str = "#2563EB"           # 主色蓝
    primary_hover: str = "#1D4ED8"
    primary_pressed: str = "#1E40AF"
    primary_soft: str = "#EFF6FF"
    text: str = "#1E293B"              # 深蓝灰正文
    secondary: str = "#5A6B82"         # 次要说明文字
    border: str = "#DDE3EC"            # 卡片描边
    hover: str = "#EFF6FF"
    disabled: str = "#94A3B8"
    success: str = "#1E7E34"
    success_soft: str = "#ECFDF5"
    error: str = "#DC2626"
    error_soft: str = "#FEF2F2"
    warning: str = "#B85C00"
    warning_soft: str = "#FFFBEB"
    radius: int = 6
    radius_large: int = 8
    border_width: int = 1
    control_height: int = 28
    row_height: int = 32
    font_small: int = 12
    font_body: int = 12
    font_section: int = 14
    font_title: int = 20
    space_xs: int = 4
    space_sm: int = 8
    space_md: int = 12
    space_lg: int = 16
    space_xl: int = 24
    motion_fast: int = 140
    motion_normal: int = 180
    motion_spring: int = 210
    shadow_blur: int = 0
    font_family: str = "'Microsoft YaHei UI'"

    def to_dict(self) -> dict:
        return asdict(self)

TOKENS = DesignTokens()

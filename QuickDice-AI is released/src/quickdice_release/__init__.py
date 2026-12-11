"""QuickDice AI Released — 采购发票发布前 9 项核对与自动过账发布助手。"""

import sys

# pymupdf 一导入就会自动加载可选的 pymupdf.layout（启动 ONNX 版面分析模型、读一个大模型文件）。
# 本项目只用 pymupdf 渲染页面、判断方向，用不到版面分析。
# 2026-12-02 实测：项目放在 E 盘（USB 机械盘）时，加载这个模型卡住 20 分钟以上，发布整批停住。
# 在任何地方导入 pymupdf 之前先把它屏蔽：pymupdf 会捕获 ImportError 并跳过。
sys.modules.setdefault("pymupdf.layout", None)  # type: ignore[arg-type]  # None = 标记为不可导入

__version__ = "0.1.0"

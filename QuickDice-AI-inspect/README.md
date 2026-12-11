# QuickDice AI Inspect — 发票核对与自动纠错助手

PySide6 桌面版工具，用于逐张对照「原发票 PDF」与「QuickDice ERP 对应凭证」，核对关键字段并按需自动纠错，最终输出中文 DOCX 核对报告。

## 设计定位
- 与 `E:\QuickDice ERP Solutions\QuickDice-AI-Project` 复用识别、参考表、API Key 和 ERP 底层操作能力。
- 包名采用独立的 `quickdice_inspect`，结构与 `QuickDice-AI-Project` 对齐，方便完善后两项目合二为一。
- 所有路径（原发票目录、参考资料目录、输出/报告目录）均由用户在界面自由选择，不固定盘符。

## 启动方式
- 双击 `launch.cmd` 启动 PySide6 桌面版（默认复用同一上级文件夹里的 `..\QuickDice-AI-Project\.venv`）。
- 排查启动问题时双击 `launch-debug.cmd`。
- 运行测试：双击 `run-tests.cmd`。

# QuickDice AI Released — 采购发票发布前核对与自动发布助手

PySide6 桌面版工具，用于逐张对照「原发票 PDF」与「QuickDice ERP 对应凭证」，核对 9 处关键字段（表头发票号、5 个日期、采购帐户、成本中心、PDF 附件）；**全部一致才点击 `Post to Ledgers` 执行发布**，任意一项不符则拦截不改数据并登记，最终输出中文 DOCX 发布报告。

## 设计定位
- 与 `E:\QuickDice ERP Solutions\QuickDice-AI-Project`、`E:\QuickDice ERP Solutions\QuickDice-AI-inspect` 保持同架构风格，复用识别缓存、参考表、API Key、Radmin LAN 守护和 ERP 底层操作能力。
- 独立包名 `quickdice_release`，单模式（核对通过即正式发布，不通过不改数据直接退出登记）。
- 所有路径（原发票目录、参考资料目录、输出/报告目录）均由用户在界面自由选择，不固定盘符。

## 启动方式
- 双击 `launch.cmd` 启动 PySide6 桌面版（默认复用同一上级文件夹里的 `..\QuickDice-AI-Project\.venv`）。
- 排查启动问题时双击 `launch-debug.cmd`。
- 运行测试：双击 `run-tests.cmd`。

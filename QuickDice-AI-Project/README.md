# QuickDice 录票助手

Windows 本地采购发票助手。流程：发票 PDF → AI 识别 → 预检（可人工确认 / 更正）→ 生成录入数据 → 驱动 QuickDice ERP 录入 → 保存 → 输出「需人工核实」清单。

本项目同时带着套件启动器的源码（`src/quickdice_launcher`，打包脚本 `scripts/build_launcher.py`）。

## 安装

双击 `setup.cmd`，自动建 `.venv` 并安装全部依赖（含 ERP 录入用的 pywinauto / pywin32 / Pillow / OpenCV）。看到 `QuickDice dependencies OK` 即成功。

也可以在 PowerShell 里指定解释器：

```powershell
.\scripts\setup.ps1 -PythonExe 'C:\Path\To\Python312\python.exe'
```

## 启动

双击 `launch.cmd` 打开界面；打不开时双击 `launch-debug.cmd` 看报错。

## 首次配置

1. 「配置」页：填公司名称和本公司 VAT，选发票目录、参考表目录，模板用 `Excel-Template\QuickDice-Inventory-Template.xlsx`。
2. 参考表（放在你自己选的参考资料目录里）：`Suppliers.xlsx`、`Cost-Centers.xlsx`、`Purchase-Accounts.xlsx`。留空也能启动，但供应商会全部判为新供应商。
3. 「模型」页：填 API Key 并测试，Key 只进 Windows 凭据管理器。

## 跑一遍

1. 打开 QuickDice ERP，停在 VAT Purchase Register 页，别做筛选、别滚列表、别点行。
2. 回到助手界面，Esc 刷新清单，Ctrl+I 跑 AI 识别，识别完成后自动预检并生成 `output\ERP-ENTRY-DATA.json`。
3. Ctrl+Return 开始录入，Ctrl+P 暂停/继续，Ctrl+T 终止。

命令行：

```powershell
$env:PYTHONPATH="$PWD\src"
.\.venv\Scripts\python.exe scripts\batch_entry.py --check-only   # 只做前置检查，不操作 ERP
.\.venv\Scripts\python.exe scripts\batch_entry.py --invoices all
```

## 数据位置

- 数据库、配置：`data\`（可用环境变量 `QUICKDICE_DATA_DIR` 改）
- 录入数据、日志、截图：`output\`（`QUICKDICE_OUTPUT_DIR`）
- 识别产物：套件文件夹旁边的 `QuickDiceOutput`（`QUICKDICE_EXTRACTION_DIR`）

这些目录第一次运行时自动生成，不进仓库。

## 开发文档

- [docs/HARD-RULES.md](docs/HARD-RULES.md)：已实测通过、不可破坏的操作顺序和规则
- [docs/ERP-AUTOMATION-NOTES.md](docs/ERP-AUTOMATION-NOTES.md)：ERP 坐标与操作序列
- [docs/AI-PHASE-RULES.md](docs/AI-PHASE-RULES.md)：AI 识别环节的约定
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)：代码结构

测试：`$env:PYTHONPATH="$PWD\src"; .\.venv\Scripts\python.exe -m pytest -q`

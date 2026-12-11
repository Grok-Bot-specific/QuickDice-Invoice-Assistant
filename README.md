# QuickDice ERP 自动化助手

驱动 QuickDice ERP 处理沙特采购发票的三个 Windows 桌面程序，加一个启动器：

| 程序 | 文件夹 | 做什么 |
|---|---|---|
| 录票 | `QuickDice-AI-Project` | 发票 PDF → AI 识别 → 预检 → 生成录入数据 → 自动录入 ERP 并保存 |
| 检票 | `QuickDice-AI-inspect` | 逐张对照原发票和 ERP 凭证，发现差异并可自动纠错，输出核对报告 |
| 发布 | `QuickDice-AI is released` | 发布前 9 项核对，全部对上后在 ERP 里过账 |
| 启动器 | `QuickDice ERP 自动化助手.exe` | 选择要打开哪个程序（源码在 `QuickDice-AI-Project/src/quickdice_launcher`） |

本仓库不含任何真实公司资料、发票、台账、日志或截图。数据库和产物目录第一次运行时自动生成。

## 快速开始

1. 装 Python 3.12+（64 位）。
2. 双击 `QuickDice-AI-Project\setup.cmd` 安装依赖（三个程序共用这个 `.venv`）。
3. 双击 `QuickDice ERP 自动化助手.exe`，选要打开的程序。

详细步骤、首次配置和使用规矩见 [使用说明.md](使用说明.md)。

## 运行要求

- Windows 10/11，屏幕 1920×1080、缩放 125%（ERP 录入按坐标点击）。
- 已安装并登录 QuickDice ERP。程序会真实写入凭证，请先在测试账套验证。
- AI 识别需要一个模型 API Key（在录票程序「模型」页填写，只存 Windows 凭据管理器）。

## 开发

```powershell
cd QuickDice-AI-Project
$env:PYTHONPATH = "$PWD\src"
.\.venv\Scripts\python.exe -m pytest -q
```

检票、发布项目同样在各自目录下设 `PYTHONPATH=src` 后用录票项目的 `.venv` 跑测试。ERP 操作的实测规则见 `QuickDice-AI-Project/docs/HARD-RULES.md`。

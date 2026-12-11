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

不用装 Python。

1. 下载源码（Code → Download ZIP）并解压。
2. 双击 `QuickDice ERP 自动化助手.exe`。第一次会提示下载运行环境，点「现在下载」：它会自动从本仓库的 [Releases](../../releases) 下载运行包（约 360 MB，只下一次，支持断点续传），校验后解压到 `runtime\python`。
3. 装好后选要打开的程序。

运行包的地址、大小和 SHA256 记在 `runtime.json` 里。也可以手动从 Releases 下载 zip，解压到套件根目录，得到 `runtime\python\python.exe`。

详细步骤、首次配置和使用规矩见 [使用说明.md](使用说明.md)。

## 运行要求

- Windows 10/11，屏幕 1920×1080、缩放 125%（ERP 录入按坐标点击）。
- 已安装并登录 QuickDice ERP。程序会真实写入凭证，请先在测试账套验证。
- AI 识别需要一个模型 API Key（在录票程序「模型」页填写，只存 Windows 凭据管理器）。

## 开发

```powershell
cd QuickDice-AI-Project
$env:PYTHONPATH = "$PWD\src"
..\runtime\python\python.exe -m pytest -q
```

检票、发布项目同样在各自目录下设 `PYTHONPATH=src` 后用 `runtime\python` 跑测试。想自己建开发环境，可在录票目录运行 `scripts\setup.ps1`（需要 Python 3.12，会建 `.venv`；`.venv` 和 `runtime\python` 都在时，程序优先用 `runtime\python`）。ERP 操作的实测规则见 `QuickDice-AI-Project/docs/HARD-RULES.md`。

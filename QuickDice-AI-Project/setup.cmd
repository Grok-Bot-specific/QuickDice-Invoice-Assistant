@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem 普通使用：打开启动器，它会自动下载并安装运行环境（runtime\python），不用装 Python。
rem 开发者想自己建 .venv：在 PowerShell 里运行 scripts\setup.ps1（需要 Python 3.12）。
if exist "%~dp0..\runtime\python\python.exe" (
  echo 运行环境已经装好了。双击上一级文件夹里的「QuickDice ERP 自动化助手.exe」即可使用。
  pause
  exit /b 0
)
if not exist "%~dp0..\QuickDice ERP 自动化助手.exe" (
  echo 找不到「QuickDice ERP 自动化助手.exe」，请确认它和三个程序文件夹放在一起。
  pause
  exit /b 1
)
start "" "%~dp0..\QuickDice ERP 自动化助手.exe"
exit /b 0

@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PY=%~dp0..\runtime\python\pythonw.exe"
if not exist "%PY%" set "PY=%~dp0..\QuickDice-AI-Project\.venv\Scripts\pythonw.exe"
if not exist "%PY%" (
  echo 还没有运行环境。请双击上一级文件夹里的「QuickDice ERP 自动化助手.exe」，它会自动下载安装。
  pause
  exit /b 1
)
set "PYTHONPATH=%~dp0src"
set "PYTHONUTF8=1"
start "" "%PY%" -m quickdice_release
exit /b 0

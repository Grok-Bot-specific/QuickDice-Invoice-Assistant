@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
rem 运行环境：先用套件自带的 runtime\python，没有再用开发用的 .venv
set "PY=%~dp0..\runtime\python\pythonw.exe"
if not exist "%PY%" set "PY=%~dp0.venv\Scripts\pythonw.exe"
if not exist "%PY%" (
  echo 还没有运行环境。请双击上一级文件夹里的「QuickDice ERP 自动化助手.exe」，它会自动下载安装。
  pause
  exit /b 1
)
set "PYTHONUTF8=1"
start "" "%PY%" "%~dp0scripts\launch_gui.pyw" %*
if errorlevel 1 (
  echo 录票程序没能打开，请双击 launch-debug.cmd 查看原因。
  pause
  exit /b 1
)
exit /b 0

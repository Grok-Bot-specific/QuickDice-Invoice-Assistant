@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set "PY=%~dp0..\runtime\python\python.exe"
if not exist "%PY%" set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo 还没有运行环境。请双击上一级文件夹里的「QuickDice ERP 自动化助手.exe」，它会自动下载安装。
  pause
  exit /b 1
)
set "PYTHONUTF8=1"
"%PY%" "%~dp0scripts\launch_gui.pyw" %*
set "QUICKDICE_EXIT_CODE=%ERRORLEVEL%"
if not "%QUICKDICE_EXIT_CODE%"=="0" pause
exit /b %QUICKDICE_EXIT_CODE%

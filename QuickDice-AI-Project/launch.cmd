@echo off
setlocal
cd /d "%~dp0"
if not exist "%~dp0.venv\Scripts\pythonw.exe" (
  echo Python environment not found. Please run setup.cmd first.
  pause
  exit /b 1
)
set "PYTHONUTF8=1"
start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0scripts\launch_gui.pyw" %*
if errorlevel 1 (
  echo QuickDice could not start. Please run launch-debug.cmd for details.
  pause
  exit /b 1
)
exit /b 0

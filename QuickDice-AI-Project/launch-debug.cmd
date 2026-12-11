@echo off
setlocal
cd /d "%~dp0"
if not exist "%~dp0.venv\Scripts\python.exe" (
  echo Python environment not found. Please run setup.cmd first.
  pause
  exit /b 1
)
set "PYTHONUTF8=1"
"%~dp0.venv\Scripts\python.exe" "%~dp0scripts\launch_gui.pyw" %*
set "QUICKDICE_EXIT_CODE=%ERRORLEVEL%"
if not "%QUICKDICE_EXIT_CODE%"=="0" pause
exit /b %QUICKDICE_EXIT_CODE%

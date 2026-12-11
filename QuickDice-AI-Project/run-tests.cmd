@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "TEMP=%~dp0.work-tmp"
set "TMP=%TEMP%"
if not exist "%TEMP%" mkdir "%TEMP%"
".venv\Scripts\python.exe" -m pytest %*
if errorlevel 1 pause

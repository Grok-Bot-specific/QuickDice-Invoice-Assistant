@echo off
cd /d "%~dp0"
set PYTHONPATH=%~dp0src
start "" "%~dp0..\QuickDice-AI-Project\.venv\Scripts\pythonw.exe" -m quickdice_release
exit /b 0

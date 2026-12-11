@echo off
cd /d "%~dp0"
set PYTHONPATH=%~dp0src
"%~dp0..\QuickDice-AI-Project\.venv\Scripts\python.exe" -m quickdice_release
pause

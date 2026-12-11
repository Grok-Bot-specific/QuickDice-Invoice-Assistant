@echo off
cd /d "%~dp0"
if not exist ".work-tmp" mkdir ".work-tmp"
set PYTHONPATH=%~dp0src
"%~dp0..\QuickDice-AI-Project\.venv\Scripts\python.exe" -m pytest tests --basetemp=.work-tmp/pytest-run -v
pause

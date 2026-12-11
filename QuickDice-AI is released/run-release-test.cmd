@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONPATH=%~dp0src
echo 即将按顺序处理：PUR-2026-018804（已发布，只验证跳过） -^> PUR-2026-018938（9 项全对才会 Post to Ledgers）
echo 请确认 QuickDice ERP 停在 VAT Purchase Register，运行期间不要动鼠标键盘。
pause
"%~dp0..\QuickDice-AI-Project\.venv\Scripts\python.exe" -X utf8 -u scripts\run_release.py PUR-2026-018804 PUR-2026-018938
pause

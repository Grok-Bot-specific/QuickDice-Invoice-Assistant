@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONPATH=%~dp0src
echo 正在运行单票真机核对测试（PUR-2026-018804，模式：仅核对不修改）...
"%~dp0..\QuickDice-AI-Project\.venv\Scripts\python.exe" -m quickdice_inspect.cli --inspect --voucher PUR-2026-018804 --mode audit_only
echo.
echo 日志已保存到：%~dp0output\cli-last-run.log
pause

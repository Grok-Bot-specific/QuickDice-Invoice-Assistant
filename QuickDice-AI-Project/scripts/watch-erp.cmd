@echo off
chcp 65001 >nul
cd /d "%~dp0.."
title ERP 手工录票观察器
echo.
echo  正在记录前台窗口切换与响应耗时。
echo  切到 ERP 正常手工录票即可，本窗口可以最小化。
echo  结束请按 Ctrl+C，或直接关闭本窗口。
echo.
".venv\Scripts\python.exe" scripts\watch_erp.py
echo.
pause

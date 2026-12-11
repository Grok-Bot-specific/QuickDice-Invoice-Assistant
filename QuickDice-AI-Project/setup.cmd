@echo off
chcp 65001 >nul
cd /d "%~dp0"
powershell.exe -NoProfile -File "%~dp0scripts\setup.ps1"
if errorlevel 1 (
  echo 安装失败，请查看以上错误。
  pause
  exit /b 1
)
echo 安装完成。双击 launch.cmd 启动。
pause

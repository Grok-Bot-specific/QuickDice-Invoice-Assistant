@echo off
cd /d "%~dp0.."
.\\.venv\\Scripts\\python.exe scripts\\erp_header_smoke.py --report docs\\phase2b\\SYNTHETIC-SMOKE.json
echo exit=%ERRORLEVEL%

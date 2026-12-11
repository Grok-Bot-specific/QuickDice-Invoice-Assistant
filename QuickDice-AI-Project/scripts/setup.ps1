param([string]$PythonExe = '')
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot -Parent)
New-Item -ItemType Directory -Force -Path '.work-tmp' | Out-Null
$env:TEMP = Join-Path (Get-Location) '.work-tmp'
$env:TMP = $env:TEMP
$env:PYTHONUTF8 = '1'

if (-not (Test-Path '.venv\Scripts\python.exe')) {
    $candidates = @()
    if ($PythonExe) { $candidates += $PythonExe }
    $candidates += "$env:USERPROFILE\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
    $command = Get-Command python -ErrorAction SilentlyContinue
    if ($command -and $command.Source -notlike '*WindowsApps*') { $candidates += $command.Source }
    $candidates += Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python*\python.exe" -ErrorAction SilentlyContinue | ForEach-Object FullName
    $selectedPython = $candidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
    if (-not $selectedPython) { throw '未找到可用 Python。请安装 Python 3.12+，或使用 -PythonExe 指定路径。' }
    & $selectedPython -c "import sys; assert sys.version_info >= (3,12), 'Python 3.12+ required'"
    if ($LASTEXITCODE -ne 0) { throw '需要 Python 3.12+' }
    & $selectedPython -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw '虚拟环境建立失败' }
}
& '.\.venv\Scripts\python.exe' -m ensurepip --upgrade
if ($LASTEXITCODE -ne 0) { throw 'pip 初始化失败' }
$dependencyFile = if (Test-Path 'requirements-lock.txt') { 'requirements-lock.txt' } else { 'requirements.txt' }
& '.\.venv\Scripts\python.exe' -m pip install -r $dependencyFile
if ($LASTEXITCODE -ne 0) { throw '依赖安装失败，请检查网络连接' }
$env:PYTHONPATH = Join-Path (Get-Location) 'src'
& '.\.venv\Scripts\python.exe' -c "import PySide6,openpyxl,pandas,pymupdf; import quickdice; print('QuickDice dependencies OK')"
if ($LASTEXITCODE -ne 0) { throw '依赖导入检查失败' }

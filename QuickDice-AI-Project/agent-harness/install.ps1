$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$cliEnv = Join-Path $project '.experiments/cli-venv'
$corePython = Join-Path $project '.venv/Scripts/python.exe'
if (-not (Test-Path (Join-Path $cliEnv 'Scripts/python.exe'))) {
    & $corePython -m venv $cliEnv
    if ($LASTEXITCODE) { throw 'CLI environment creation failed' }
}
$python = Join-Path $cliEnv 'Scripts/python.exe'
& $python -m pip install 'click>=8,<9' 'prompt-toolkit>=3,<4' 'setuptools>=75'
if ($LASTEXITCODE) { throw 'Dependency installation failed' }
$shared = Join-Path $project '.venv/Lib/site-packages'
Set-Content -LiteralPath (Join-Path $cliEnv 'Lib/site-packages/quickdice-core-deps.pth') -Value $shared -Encoding utf8
& $python -m pip install --no-deps --no-build-isolation -e $PSScriptRoot
if ($LASTEXITCODE) { throw 'Harness installation failed' }
Write-Host 'Installed isolated quickdice command. No global PATH change.'

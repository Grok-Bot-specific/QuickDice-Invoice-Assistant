"""把 scripts/watch_erp.py 打包成可独立分发的采集器包（目标机无需装 Python）。

产物：dist/QuickDice-录票采集器/
    QuickDiceWatcher.exe     单文件采集器（PyInstaller onefile）
    1-开始收集.cmd           中文引导 + 启动
    2-导出数据.cmd           把 data\\*.jsonl 打成 zip 放桌面
    导出数据.ps1             导出逻辑（cmd 只负责调用）
    使用说明.txt             给同事看的说明
    data\\                   采集数据，首次运行自动生成

用法：
    python scripts/build_collector.py
    python scripts/build_collector.py --pyi output/buildenv/Scripts/pyinstaller.exe

PyInstaller 不在项目 venv 里（构建期工具，不进运行时依赖）。临时装法：
    <任意 python> -m venv output/buildenv
    output/buildenv/Scripts/python.exe -m pip install pyinstaller
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "watch_erp.py"
DIST = ROOT / "dist" / "QuickDice-录票采集器"
EXE_NAME = "QuickDiceWatcher.exe"

CMD_START = r"""@echo off
cd /d "%~dp0"
title QuickDice 录票采集器
echo.
echo   ============================================================
echo    QuickDice 录票采集器
echo   ============================================================
echo.
echo    1) 按任意键开始记录
echo    2) 正常打开 ERP 录票，这个黑窗口最小化即可
echo    3) 录完按 Ctrl+C 停止
echo       如果提示 Terminate batch job，按 N
echo       直接关掉黑窗口也行，已记录的数据不会丢
echo.
echo    只记窗口标题、点击位置、弹窗文字；不截图、不录键盘、不联网。
echo.
pause >nul
cls
"%~dp0QuickDiceWatcher.exe"
echo.
echo  已停止。下一步：双击「2-导出数据.cmd」，把数据打包成 zip。
echo.
pause
"""

CMD_EXPORT = r"""@echo off
cd /d "%~dp0"
title 导出录票数据
if not exist "%~dp0data\*.jsonl" (
    echo.
    echo   data 目录里还没有数据。
    echo   先双击「1-开始收集.cmd」录一张票，再回来导出。
    echo.
    pause
    exit /b 1
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0导出数据.ps1"
pause
"""

PS1_EXPORT = r"""$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$dataDir = Join-Path $root 'data'
$files = @(Get-ChildItem -Path $dataDir -Filter *.jsonl -File -ErrorAction SilentlyContinue)
if ($files.Count -eq 0) {
    Write-Host '  没有找到 jsonl 数据。'
    exit 1
}

# 采集器没停就导出也能成功，但数据只到此刻，提醒一句
$running = $false
try {
    $m = [System.Threading.Mutex]::OpenExisting('Local\QuickDiceWatcher.Singleton')
    $m.Dispose()
    $running = $true
} catch { $running = $false }
if ($running) {
    Write-Host ''
    Write-Host '  注意：采集器还在运行，导出的数据只到当前为止。'
    Write-Host '        建议先停止采集器（Ctrl+C，提示 Terminate batch job 时按 N）再导出。'
}

# 采集器占用着文件时 Compress-Archive 会拒绝读取，先按共享读复制到临时目录
$stage = Join-Path $env:TEMP ('qdw-export-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $stage -Force | Out-Null
try {
    foreach ($f in $files) {
        $src = [System.IO.File]::Open($f.FullName, [System.IO.FileMode]::Open,
                                      [System.IO.FileAccess]::Read, [System.IO.FileShare]::ReadWrite)
        try {
            $dst = [System.IO.File]::Create((Join-Path $stage $f.Name))
            try { $src.CopyTo($dst) } finally { $dst.Close() }
        } finally { $src.Close() }
    }
    $desktop = [Environment]::GetFolderPath('Desktop')
    $name = '录票数据-' + [System.Net.Dns]::GetHostName() + '-' + (Get-Date -Format 'yyyyMMdd-HHmm') + '.zip'
    $zip = Join-Path $desktop $name
    if (Test-Path $zip) { Remove-Item $zip -Force }
    Compress-Archive -Path (Join-Path $stage '*.jsonl') -DestinationPath $zip -Force
} finally {
    Remove-Item $stage -Recurse -Force -ErrorAction SilentlyContinue
}

$size = [math]::Round((Get-Item $zip).Length / 1KB, 1)
Write-Host ''
Write-Host ('  已打包 ' + $files.Count + ' 个文件，共 ' + $size + ' KB')
Write-Host ('  ' + $zip)
Write-Host ''
Write-Host '  把这个 zip 发回给城哥即可。'
"""

README = r"""QuickDice 录票采集器 · 使用说明
=================================

一、它记录什么
    1. 你切到了哪个窗口、每个窗口停了多久
    2. 鼠标在哪里点击（坐标和所在窗口）
    3. 弹出了什么提示框、弹窗停留多久

    用于把自动录票程序的等待时间和弹窗判断调到和真人操作一致。

二、怎么用
    1. 双击「1-开始收集.cmd」，按任意键开始
    2. 正常打开 ERP 录票，黑窗口最小化，不要关
    3. 录完按 Ctrl+C 停止；提示 Terminate batch job 时按 N
       （直接关掉黑窗口也可以，已记录的数据不会丢）
    4. 双击「2-导出数据.cmd」，桌面会生成一个 zip
    5. 把 zip 发回给城哥

三、不会采集什么
    不截图、不录屏、不记录键盘输入、不联网上传。
    只读窗口标题、窗口尺寸、鼠标点击坐标、弹窗上的文字。
    数据只存在本机 data 目录里，只有你手动导出的 zip 会离开这台电脑。

四、建议怎么录
    · 至少完整录 3-5 张真票，包含新建供应商、上传明细、保存
    · 遇到报错弹窗别马上点掉，停 1-2 秒再关，这样才能测出弹窗停留时间
    · 一张录完直接接着录下一张，中途不要关闭采集器
    · 全程保持同一个屏幕缩放比例，不要中途改分辨率

五、出问题
    · 双击没反应：可能已经开着一个，看任务栏有没有黑窗口
    · 杀毒软件报警：exe 由 PyInstaller 打包，加白名单即可
    · 数据在 data\ 下，文件名带时间戳，每次启动生成一个文件
"""


def find_pyi(explicit: str | None) -> str:
    if explicit:
        if Path(explicit).is_file():
            return explicit
        raise SystemExit(f"--pyi 指定的文件不存在：{explicit}")
    for name in ("pyinstaller.exe", "pyinstaller"):
        found = shutil.which(name)
        if found:
            return found
    raise SystemExit(
        "找不到 PyInstaller。装到独立环境再用 --pyi 指过去：\n"
        "  <任意 python> -m venv output/buildenv\n"
        "  output/buildenv/Scripts/python.exe -m pip install pyinstaller"
    )


def build_exe(pyi: str, work: Path) -> Path:
    cmd = [
        pyi,
        "--onefile", "--console", "--name", EXE_NAME,
        "--distpath", str(work / "dist"),
        "--workpath", str(work / "build"),
        "--specpath", str(work),
        "--clean", "--noconfirm", "--log-level", "WARN",
        "--exclude-module", "tkinter",
        "--exclude-module", "unittest",
        "--exclude-module", "pydoc",
        "--exclude-module", "test",
        str(SCRIPT),
    ]
    print("打包中……")
    result = subprocess.run(cmd)
    if result.returncode != 0:
        raise SystemExit(f"PyInstaller 失败，退出码 {result.returncode}")
    exe = work / "dist" / EXE_NAME
    if not exe.is_file():
        raise SystemExit(f"没有生成 {exe}")
    return exe


def write_text(path: Path, text: str, encoding: str, bom: bool = False) -> None:
    """统一写 CRLF。cmd 批处理用 LF 换行时，if (...) 这类块语句会被解析成两条命令。"""
    body = text.replace("\r\n", "\n").replace("\n", "\r\n").encode(encoding)
    path.write_bytes((b"\xef\xbb\xbf" if bom else b"") + body)


def assemble(exe: Path) -> None:
    if DIST.exists():
        shutil.rmtree(DIST)
    DIST.mkdir(parents=True)
    shutil.copy2(exe, DIST / EXE_NAME)
    (DIST / "data").mkdir()
    # cmd 用 GBK（中文 Windows 控制台默认 936）；ps1 / txt 用 UTF-8 BOM（PS 5.1 与记事本都认）
    write_text(DIST / "1-开始收集.cmd", CMD_START, "gbk")
    write_text(DIST / "2-导出数据.cmd", CMD_EXPORT, "gbk")
    write_text(DIST / "导出数据.ps1", PS1_EXPORT, "utf-8", bom=True)
    write_text(DIST / "使用说明.txt", README, "utf-8", bom=True)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="打包独立采集器")
    parser.add_argument("--pyi", help="pyinstaller 可执行文件路径")
    args = parser.parse_args(argv)
    if not SCRIPT.is_file():
        raise SystemExit(f"找不到 {SCRIPT}")
    pyi = find_pyi(args.pyi)
    with tempfile.TemporaryDirectory(prefix="qdw-") as tmp:
        exe = build_exe(pyi, Path(tmp))
        assemble(exe)

    size = (DIST / EXE_NAME).stat().st_size / 1024 / 1024
    print(f"\n发布包：{DIST}")
    for item in sorted(DIST.rglob("*")):
        mark = "/" if item.is_dir() else ""
        extra = f"  ({size:.1f} MB)" if item.name == EXE_NAME else ""
        print(f"  {item.relative_to(DIST)}{mark}{extra}")

    zip_path = DIST.parent / f"{DIST.name}.zip"
    if zip_path.exists():
        zip_path.unlink()
    shutil.make_archive(str(zip_path.with_suffix("")), "zip", DIST.parent, DIST.name)
    print(f"\n可直接发送：{zip_path}  ({zip_path.stat().st_size/1024/1024:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

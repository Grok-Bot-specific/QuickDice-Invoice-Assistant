"""打包启动器外壳：生成多尺寸图标 → PyInstaller 打成单个 exe → 放到套件第一层。

用法（在任意装了 Pillow 和 PyInstaller 的 Python 里运行）：
    python scripts/build_launcher.py [--work <临时打包目录>]

- 图标：assets/QuickDice_ERP_Solutions.png（原图不动）→ assets/QuickDice_ERP_Solutions.ico，
  含 16/24/32/48/64/128/256 七个尺寸，每个都由原图 LANCZOS 高质量缩小（只缩不放、不拉伸）。
- exe：src/quickdice_launcher/stub.py，--onefile --noconsole，含选择窗（tkinter）和 psutil，不含 Qt。
- 打包临时目录默认放系统临时文件夹（E 盘是 USB 机械盘，在上面打包很慢）。
- 成品先写临时名再 os.replace 到 `<套件根>/QuickDice ERP 自动化助手.exe`（E 盘 exFAT 覆盖规则）。
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
SUITE_ROOT = PROJECT.parent
PNG = PROJECT / "assets" / "QuickDice_ERP_Solutions.png"
ICO = PROJECT / "assets" / "QuickDice_ERP_Solutions.ico"
STUB = PROJECT / "src" / "quickdice_launcher" / "stub.py"
EXE_NAME = "QuickDice ERP 自动化助手"
ICON_SIZES = (16, 24, 32, 48, 64, 128, 256)


def make_icon() -> Path:
    from PIL import Image

    src = Image.open(PNG).convert("RGBA")
    side = min(src.size)
    if src.size[0] != src.size[1]:  # 非正方形：居中裁成正方形，避免拉伸
        left, top = (src.size[0] - side) // 2, (src.size[1] - side) // 2
        src = src.crop((left, top, left + side, top + side))
    sizes = [s for s in ICON_SIZES if s <= side]  # 只缩不放
    frames = [src.resize((s, s), Image.Resampling.LANCZOS) for s in sizes]
    tmp = ICO.with_suffix(".ico.tmp")
    frames[-1].save(tmp, format="ICO", sizes=[(s, s) for s in sizes], append_images=frames[:-1])
    os.replace(tmp, ICO)
    return ICO


def build(work: Path) -> Path:
    work.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--noconsole",
           "--name", EXE_NAME, "--icon", str(ICO),
           "--paths", str(PROJECT / "src"), "--hidden-import", "psutil",
           "--hidden-import", "pythoncom", "--hidden-import", "win32com.shell.shell",
           "--distpath", str(work / "dist"), "--workpath", str(work / "build"), "--specpath", str(work),
           str(STUB)]
    subprocess.run(cmd, check=True)
    built = work / "dist" / f"{EXE_NAME}.exe"
    target = SUITE_ROOT / f"{EXE_NAME}.exe"
    tmp = SUITE_ROOT / f"{EXE_NAME}.exe.tmp"
    shutil.copyfile(built, tmp)
    os.replace(tmp, target)
    return target


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--work", default=str(Path(tempfile.gettempdir()) / "quickdice-launcher-build"))
    args = parser.parse_args()
    print("图标：", make_icon())
    target = build(Path(args.work))
    print(f"完成：{target}（{target.stat().st_size // 1024} KB）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

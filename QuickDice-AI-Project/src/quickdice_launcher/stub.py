"""exe 的入口（打包成第一层的 `QuickDice ERP 自动化助手.exe`）：选择窗就在 exe 里，秒开。

exe 所在的文件夹就是套件根目录，三个程序都从那里找。出错时用 Windows 原生消息框给中文提示，不闪退。
"""

from __future__ import annotations

import ctypes
import sys
from pathlib import Path


def main() -> int:
    root = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[3]
    try:
        from quickdice_launcher.__main__ import main as run

        return run(["--root", str(root), *sys.argv[1:]])
    except Exception as exc:  # noqa: BLE001
        ctypes.windll.user32.MessageBoxW(
            None, f"启动器没能打开。\n\n{type(exc).__name__}: {exc}", "QuickDice ERP 自动化助手", 0x10)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

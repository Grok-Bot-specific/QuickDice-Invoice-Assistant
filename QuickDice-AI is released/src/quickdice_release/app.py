"""桌面应用入口（支持 --smoke-test 离屏冒烟验证）。"""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

from PySide6.QtWidgets import QApplication

from .ui.window import ReleaseMainWindow


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="QuickDice AI Released 桌面端")
    parser.add_argument("--config-dir", type=str, default="", help="配置存放目录（可选）")
    parser.add_argument("--smoke-test", action="store_true", help="创建主窗口后立即退出（自动化测试用）")
    args = parser.parse_args(argv)

    app = QApplication(sys.argv)
    cfg_dir = Path(args.config_dir) if args.config_dir else None
    win = ReleaseMainWindow(config_dir=cfg_dir)
    if args.smoke_test:
        win.close()
        return 0
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())

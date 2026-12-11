"""python -m quickdice_launcher [--root <套件根目录>] [--smoke]

--root   套件根目录（三个项目所在的文件夹）。外壳 exe 会传自己所在的文件夹；不传则按源码位置推算。
--smoke  冒烟：建好窗口、检查三个项目都找得到，然后退出（不拉起任何程序）。
"""

from __future__ import annotations

import argparse
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    from . import core

    parser = argparse.ArgumentParser(prog="quickdice_launcher")
    parser.add_argument("--root", default="")
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve() if args.root else core.suite_root_default()

    from .window import ChooserWindow, show_existing

    if not args.smoke and show_existing():
        return 0
    win = ChooserWindow(root)
    if args.smoke:
        problems = [p for spec in core.APPS for p in core.missing_parts(root, spec)]
        print(f"套件根目录：{root}")
        print(f"按钮：{[b.title_text for b in win.buttons.values()]}")
        print("三个项目都找得到" if not problems else "缺少：\n" + "\n".join(problems))
        return 0 if not problems else 1
    return win.run()


if __name__ == "__main__":
    raise SystemExit(main())

"""支持 `python -m quickdice_release` 直接启动桌面端。"""
from __future__ import annotations

from .app import main

if __name__ == "__main__":
    raise SystemExit(main())

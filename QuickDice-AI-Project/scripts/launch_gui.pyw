"""Double-click bootstrap: absolute imports, startup logs and visible failures."""
from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import sys
import traceback


PROJECT_ROOT = Path(__file__).resolve().parents[1]
STARTUP_LOG = PROJECT_ROOT / "data" / "logs" / "startup.log"


def log_startup(message: str) -> None:
    """写启动日志。写不进去也绝不能把应用拦死。

    E 盘是 exFAT，对已存在文件的追加写会 Permission denied（本项目已知约束），
    而启动日志恰恰是第一个动作，失败会直接抛出、应用起不来。
    """
    try:
        STARTUP_LOG.parent.mkdir(parents=True, exist_ok=True)
        with STARTUP_LOG.open("a", encoding="utf-8") as stream:
            stream.write(f"{datetime.now().astimezone().isoformat(timespec='seconds')} {message}\n")
    except OSError:
        pass


def show_error(message: str) -> None:
    # This application's own error dialog must also work if Qt cannot be imported.
    if os.name == "nt":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, message, "QuickDice - 启动提示", 0x10)
    elif sys.stderr:
        print(message, file=sys.stderr)


def main() -> int:
    try:
        os.chdir(PROJECT_ROOT)
        sys.path.insert(0, str(PROJECT_ROOT / "src"))
        log_startup(f"START pid={os.getpid()} python={sys.executable}")
        from quickdice.app import main as application_main
        result = application_main()
        log_startup(f"EXIT pid={os.getpid()} code={result}")
        if result == 2:
            show_error("已有 QuickDice 助手实例使用此数据库。请切换到现有窗口，或关闭后再启动。")
        elif result:
            show_error(f"QuickDice 启动/运行失败（代码 {result}）。\n日志：{STARTUP_LOG}")
        return result
    except SystemExit as exc:
        result = int(exc.code or 0)
        log_startup(f"EXIT pid={os.getpid()} code={result}")
        return result
    except Exception:
        details = traceback.format_exc()
        try:
            log_startup(details)
            location = f"详细错误已保存：\n{STARTUP_LOG}"
        except OSError:
            location = "无法写入启动日志，请运行 launch-debug.cmd 查看错误。"
        if sys.stderr:
            print(details, file=sys.stderr)
        show_error(f"QuickDice 无法启动。\n\n{details.strip().splitlines()[-1]}\n\n{location}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

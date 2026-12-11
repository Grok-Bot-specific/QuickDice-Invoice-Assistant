"""Application entry point. CLI Dry Run is useful for repeatable verification."""
from __future__ import annotations

import argparse
from datetime import date
import json
from pathlib import Path
import sys

from .scanner import PROJECT_ROOT
from .storage import Store


def main() -> int:
    parser = argparse.ArgumentParser(description="QuickDice AI Auto Invoice · 本地 OCR 审核 / Dry Run")
    parser.add_argument("--data-dir", type=Path, default=PROJECT_ROOT / "data")
    parser.add_argument("--demo", action="store_true", help="Create/load clearly labelled synthetic examples")
    parser.add_argument("--dry-run", action="store_true", help="Run demo simulation without GUI (requires --demo)")
    parser.add_argument("--smoke-test", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--erp-probe", action="store_true", help=argparse.SUPPRESS)
    # 应用内「重启」按钮拉起的新实例带这个参数：先等旧实例退出释放锁再启动
    parser.add_argument("--wait-lock", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.erp_probe:
        from .erp.probe import probe_selectors
        from .erp.quickdice_selectors import observed_selectors
        rows = probe_selectors(observed_selectors())
        print(json.dumps([{"name": r.name, "status": r.status, "detail": r.detail} for r in rows], ensure_ascii=False))
        return 0
    store = Store(args.data_dir / "quickdice.sqlite3")
    # QLockFile prevents two app instances from recovering each other's active jobs.
    from PySide6.QtCore import QLockFile
    lock = QLockFile(str(store.path) + ".lock")
    # 原来这里写 setStaleLockTime(0)，含义是"锁永不过期"。一旦进程崩溃（或被杀），
    # 锁文件留在原地，之后每次启动 tryLock 都失败 → 返回 2 → 弹一个模态框等人点，
    # 用户看到的现象就是"双击没反应、没有窗口"（2026-11-20 实际踩到）。
    # 改成 30 秒超时，并在失败时主动清一次失效锁再重试。
    lock.setStaleLockTime(30_000)
    acquired = lock.tryLock(0)
    if not acquired and args.wait_lock:
        # 自重启场景：旧实例正在退出，最多等 30 秒把锁让出来
        import time as _time
        for _ in range(60):
            _time.sleep(0.5)
            if lock.tryLock(0):
                acquired = True
                break
    if not acquired:
        lock.removeStaleLockFile()
        if not lock.tryLock(0) and args.wait_lock:
            # 自重启：旧实例可能刚退出但锁文件还没到 30s stale，
            # removeStaleLockFile 不会删，这里强制删一次再试，
            # 否则新实例直接 return 2 退出（2026-11-20 重启后不启动的根因）。
            try:
                Path(str(store.path) + ".lock").unlink()
            except OSError:
                pass
            acquired = lock.tryLock(0)
    if not acquired:
        print("此数据库已有 QuickDice 助手实例运行，请先关闭另一个窗口。", file=sys.stderr)
        return 2
    store.recover_interrupted()
    if args.dry_run:
        if not args.demo:
            parser.error("--dry-run requires --demo in phase 1")
        from .demo import create_demo
        from .dry_run import DryRunService
        company_id, config = create_demo(args.data_dir / "demo", store)
        service = DryRunService(store)
        service.scan(company_id, config)
        result = service.run(company_id, config, original_date=date(2026, 9, 15))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["paused"] == 0 else 1
    from PySide6.QtWidgets import QApplication
    from .ui.style import STYLE
    from .ui.window import MainWindow
    application = QApplication(sys.argv[:1])
    application.setApplicationName("QuickDice AI Auto Invoice")
    application.setOrganizationName("QuickDice Local Tools")
    # 供「重启应用」在退出前主动解锁，新实例不用等 30s 也能立刻接上
    application._quickdice_lock = lock
    application.setStyle("Fusion")
    application.setStyleSheet(STYLE)
    window = MainWindow(store, args.data_dir / "demo")
    if args.demo:
        window._demo()
    window.show()
    # 识别缓存按天回收，窗口画完再跑，不占启动时间（2026-11-22 用户要求清旧缓存）。
    try:
        from PySide6.QtCore import QTimer
        from .cleanup import purge_old_caches
        from .erp.entrydata import DEFAULT_EXTRACTION_ROOT
        QTimer.singleShot(3000, lambda: purge_old_caches(DEFAULT_EXTRACTION_ROOT))
    except Exception:
        pass
    if args.smoke_test:
        # Native launch/close verification, using an isolated --data-dir.
        from PySide6.QtCore import QTimer
        QTimer.singleShot(1000, window.close)
    result = application.exec()
    lock.unlock()
    return result


if __name__ == "__main__":
    raise SystemExit(main())

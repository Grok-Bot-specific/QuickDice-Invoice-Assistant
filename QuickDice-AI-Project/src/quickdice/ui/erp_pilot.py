"""ERP pilot panel: runs UIA probes inside the interactive app process."""
from __future__ import annotations

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QTableWidgetItem, QVBoxLayout

from .components import ModernTable, SecondaryButton


def text(value: str, role: str = "", wrap: bool = True) -> QLabel:
    label = QLabel(value)
    if role:
        label.setProperty("role", role)
    label.setWordWrap(wrap)
    return label


class ProbeThread(QThread):
    finished_rows = Signal(list, str)

    def __init__(self, timeout: float = 3.0):
        super().__init__()
        self.timeout = timeout

    def run(self):
        import json
        import os
        from pathlib import Path
        import subprocess
        import sys

        root = Path(__file__).resolve().parents[3]
        env = dict(os.environ)
        env["PYTHONPATH"] = str(root / "src") + os.pathsep + env.get("PYTHONPATH", "")
        try:
            done = subprocess.run(
                [sys.executable, "-m", "quickdice.erp.probe_cli"],
                capture_output=True, text=True, encoding="utf-8", env=env, timeout=90,
            )
            if done.returncode != 0:
                self.finished_rows.emit([], (done.stderr or "").strip() or "探测进程失败")
                return
            rows = json.loads(done.stdout.strip().splitlines()[-1])
            self.finished_rows.emit([(r["name"], r["status"], r["detail"]) for r in rows], "")
        except Exception as exc:  # pragma: no cover - depends on desktop state
            self.finished_rows.emit([], str(exc))


class ErpPilotDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("ERP 试点 · 控件检测")
        self.resize(760, 520)
        layout = QVBoxLayout(self)
        layout.addWidget(text("在应用进程内检测 QuickDice 控件，检测结果反映当前桌面会话。", "muted"))
        actions = QHBoxLayout()
        self.probe_button = SecondaryButton("检测控件")
        self.probe_button.clicked.connect(self._probe)
        actions.addWidget(self.probe_button)
        actions.addStretch()
        layout.addLayout(actions)
        self.table = ModernTable(["控件", "状态", "详情"])
        layout.addWidget(self.table, 1)
        self.status = text("", "muted")
        layout.addWidget(self.status)
        self.thread = None

    def _probe(self):
        self.probe_button.setEnabled(False)
        self.status.setText("检测中…")
        self.thread = ProbeThread()
        self.thread.finished_rows.connect(self._done)
        self.thread.start()

    def _done(self, rows, error):
        self.probe_button.setEnabled(True)
        self.table.setRowCount(len(rows))
        for row, values in enumerate(rows):
            for column, value in enumerate(values):
                self.table.setItem(row, column, QTableWidgetItem(str(value)))
        if error:
            self.status.setText(f"检测失败：{error}")
            return
        ok = sum(1 for values in rows if values[1] == "ok")
        self.status.setText(f"共 {len(rows)} 项，找到 {ok} 项")

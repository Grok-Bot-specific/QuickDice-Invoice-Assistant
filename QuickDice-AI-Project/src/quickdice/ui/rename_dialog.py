"""录入完成后询问是否把录入成功的 PDF 改成「已录」文件名（2026-11-22 用户要求）。

用户习惯：录完的发票改名为 `凭证号=月日=票号.pdf`（例：PUR-2026-019893=1026=00777.pdf），
改了名就表示已录、已核实，应用之后不再识别和列出它。

交互（用户原话整理）：
  · 弹窗列出本批录入成功的票，展示「原文件名 → 新文件名」；
  · 「确认更改」：立即改名；
  · 「核实后更改」：弹窗不关，收成屏幕右下角的小条；用户去 ERP 核实后，在小条上点「已核实，确认更改」；
  · 直接关掉弹窗 = 不改名（用户自己已处理或要手动改）。
"""
from __future__ import annotations

import re
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QApplication, QDialog, QHBoxLayout, QHeaderView, QLabel, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from .components import PrimaryButton, SecondaryButton

_BAD = re.compile(r'[\\/:*?"<>|]')


def entered_name(voucher: str, invoice_date: str, invoice_no: str) -> str:
    """凭证号=月日=票号.pdf；票号里文件名不允许的字符（如 / ）换成 -（用户习惯：INV/074 → INV-074）。"""
    digits = re.sub(r"\D", "", str(invoice_date or ""))
    mmdd = digits[4:8] if len(digits) >= 8 else ""
    safe_no = _BAD.sub("-", str(invoice_no or "").strip())
    return f"{voucher}={mmdd}={safe_no}.pdf"


def original_pdf(source: str | Path) -> Path:
    """录入时若用的是「转正」副本（…/corrected/x.pdf），改名对象是同名原件。"""
    path = Path(str(source))
    if path.parent.name == "corrected":
        return path.parent.parent / path.name
    return path


def build_plan(results: list[dict], rows: dict) -> list[tuple[str, Path, Path]]:
    """[(票号, 原路径, 新路径)]：只取本批录入成功、有凭证号、原文件还在、还没改过名的票。"""
    plan = []
    for item in results or []:
        if not item.get("ok") or not item.get("voucher_no"):
            continue
        key = str(item.get("invoice") or "")
        entry = rows.get(key) or {}
        src = original_pdf(entry.get("source_pdf") or "")
        if not src.is_file() or src.name.upper().startswith("PUR-"):
            continue
        target = src.with_name(entered_name(item["voucher_no"], entry.get("invoice_date") or "", key))
        plan.append((key, src, target))
    return plan


def apply_plan(plan: list[tuple[str, Path, Path]]) -> list[str]:
    """执行改名，返回每条结果说明；转正副本一并删掉（原件已改名，副本无用）。"""
    lines = []
    for key, src, dst in plan:
        if dst.exists():
            lines.append(f"[跳过] {key}：目标已存在 {dst.name}")
            continue
        try:
            src.rename(dst)
            lines.append(f"[已改名] {src.name} → {dst.name}")
        except OSError as exc:
            lines.append(f"[失败] {key}：{exc}")
            continue
        copy = src.parent / "corrected" / src.name
        try:
            copy.unlink(missing_ok=True)
        except OSError:
            pass
    return lines


class RenameDialog(QDialog):
    """非模态：用户可以先去 ERP 核实，弹窗收成小条留在屏幕角落。"""

    renamed = Signal(list)          # 改名结果说明
    declined = Signal()             # 关闭 = 不改名

    def __init__(self, plan: list[tuple[str, Path, Path]], parent=None):
        super().__init__(parent, Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint)
        self.plan = plan
        self._done = False
        self.setWindowTitle("录入完成：是否允许自动更改文件名称？")
        self.setModal(False)
        box = QVBoxLayout(self)
        self.full = QWidget()
        full = QVBoxLayout(self.full)
        full.setContentsMargins(0, 0, 0, 0)
        full.addWidget(QLabel(f"本批录入成功 {len(plan)} 张。是否允许把文件名改成「已录」格式："
                              "凭证号=月日=票号.pdf？改名后这些票不再出现在待录清单。"))
        table = QTableWidget(len(plan), 3)
        table.setHorizontalHeaderLabels(["发票号", "原文件名", "新文件名"])
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        for col in range(3):
            table.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        for row, (key, src, dst) in enumerate(plan):
            for col, value in enumerate((key, src.name, dst.name)):
                table.setItem(row, col, QTableWidgetItem(value))
        full.addWidget(table, 1)
        buttons = QHBoxLayout()
        buttons.addStretch()
        self.later_btn = SecondaryButton("核实后更改")
        self.later_btn.clicked.connect(self.collapse)
        self.ok_btn = PrimaryButton("确认更改")
        self.ok_btn.clicked.connect(self.confirm)
        buttons.addWidget(self.later_btn)
        buttons.addWidget(self.ok_btn)
        full.addLayout(buttons)
        box.addWidget(self.full)
        # 收起后的小条：只留提示 + 展开 + 已核实确认
        self.mini = QWidget()
        mini = QHBoxLayout(self.mini)
        mini.setContentsMargins(0, 0, 0, 0)
        mini.addWidget(QLabel(f"{len(plan)} 张待核实后改名"))
        expand = SecondaryButton("展开")
        expand.clicked.connect(self.expand)
        verified = PrimaryButton("已核实，确认更改")
        verified.clicked.connect(self.confirm)
        mini.addWidget(expand)
        mini.addWidget(verified)
        self.mini.hide()
        box.addWidget(self.mini)
        self.resize(820, 360)

    def confirm(self) -> None:
        self._done = True
        self.renamed.emit(apply_plan(self.plan))
        self.accept()

    def collapse(self) -> None:
        """核实后更改：不关弹窗，收成右下角小条。"""
        self.full.hide()
        self.mini.show()
        self.adjustSize()
        screen = QApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            self.move(area.right() - self.width() - 24, area.bottom() - self.height() - 24)

    def expand(self) -> None:
        self.mini.hide()
        self.full.show()
        self.resize(820, 360)

    def done(self, result: int) -> None:      # 关闭 / Esc / 右上角 X 都走这里
        if not self._done:
            self.declined.emit()
        super().done(result)

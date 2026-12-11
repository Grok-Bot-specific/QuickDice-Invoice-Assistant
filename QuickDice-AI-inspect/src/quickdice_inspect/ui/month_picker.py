"""申报月份选择器：年份 + 月份，都能下拉选也能直接输入（用户 2026-12-05 要求三个应用统一）。

对外仍用「YYYY-MM」读写（text() / setText()），配置格式和后面的逻辑都不用改。
月份为空或选「不填」时 text() 返回空串，等同原来留空 = 不做跨月调整。
客户首次安装时界面必须全空白（2026-12-03 规则）：年份、月份默认都是空的。
填了月份而年份还空着时，自动填上当年。
"""
from __future__ import annotations

import re
from datetime import date

from PySide6.QtCore import QRegularExpression
from PySide6.QtGui import QRegularExpressionValidator
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QWidget


def _combo(items: list[str], width: int, name: str, pattern: str) -> QComboBox:
    box = QComboBox()
    box.setEditable(True)
    box.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
    box.addItems(items)
    box.setFixedWidth(width)
    box.setAccessibleName(name)
    box.lineEdit().setValidator(QRegularExpressionValidator(QRegularExpression(pattern)))
    box.setCurrentIndex(-1)
    box.setEditText("")
    return box


class YearMonthPicker(QWidget):
    def __init__(self, value: str = "", parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        this = date.today().year
        self.year = _combo([str(y) for y in range(this - 3, this + 3)], 84, "申报年份", r"\d{0,4}")
        self.month = _combo([f"{m:02d}" for m in range(1, 13)], 64, "申报月份", r"(0?[1-9]|1[0-2])?")
        self.year.lineEdit().setPlaceholderText("年")
        self.month.lineEdit().setPlaceholderText("月")
        lay.addWidget(self.year)
        lay.addWidget(self.month)
        self.month.currentTextChanged.connect(self._fill_year)
        self.setText(value)

    @staticmethod
    def _int(box: QComboBox) -> int:
        hit = re.search(r"\d+", box.currentText() or "")
        return int(hit[0]) if hit else 0

    def _fill_year(self, _text: str = "") -> None:
        if 1 <= self._int(self.month) <= 12 and not 2000 <= self._int(self.year) <= 2100:
            self.year.setEditText(str(date.today().year))

    def text(self) -> str:
        y, m = self._int(self.year), self._int(self.month)
        return f"{y}-{m:02d}" if 2000 <= y <= 2100 and 1 <= m <= 12 else ""

    def setText(self, value: str) -> None:
        hit = re.fullmatch(r"\s*(\d{4})-(\d{1,2})\s*", str(value or ""))
        if hit and 1 <= int(hit[2]) <= 12:
            self.year.setEditText(hit[1])
            self.month.setEditText(f"{int(hit[2]):02d}")
        else:
            self.month.setEditText("")
            self.year.setEditText("")

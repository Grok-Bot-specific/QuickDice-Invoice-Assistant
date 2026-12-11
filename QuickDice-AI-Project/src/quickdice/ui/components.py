"""Reusable native desktop components. All animations are finite and event driven."""
from __future__ import annotations
import os
from PySide6.QtCore import (QByteArray, QEasingCurve, QPointF, QPropertyAnimation, QRectF,
                           QSize, Qt, QTimer, QVariantAnimation, Property, Signal)
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QAbstractButton,
    QAbstractItemView,
    QComboBox,
    QDateEdit,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QProgressBar,
    QScrollBar,
    QStackedLayout,
    QTableWidget,
    QVBoxLayout,
    QWidget)

from .icons import icon, svg_bytes
from .tokens import TOKENS as T


def repolish(widget: QWidget) -> None:
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    widget.update()


class MotionPreferences:
    """Read Windows client-area animation preference without changing system settings."""
    @staticmethod
    def reduced() -> bool:
        if os.getenv("QUICKDICE_REDUCED_MOTION") == "1":
            return True
        if os.name == "nt":
            try:
                import ctypes
                enabled = ctypes.c_int(1)
                if ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0):
                    return not bool(enabled.value)
            except (AttributeError, OSError):
                pass
        return False

    @classmethod
    def duration(cls, duration: int) -> int:
        return 0 if cls.reduced() else duration


class SecondaryButton(QPushButton):
    STATES = {"normal", "hover", "pressed", "focused", "disabled", "loading", "success", "error"}

    def __init__(self, text: str = "", parent=None, icon_name: str = ""):
        super().__init__(text, parent)
        self.setMinimumHeight(T.control_height)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self.setAccessibleName(text)
        self.setProperty("state", "normal")
        self._original_text = text
        self._icon_name = icon_name
        if icon_name:
            self.setIcon(icon(icon_name))
        self.setIconSize(QSize(18, 18))

    def set_state(self, state: str) -> None:
        if state not in self.STATES:
            raise ValueError(f"Unknown control state: {state}")
        self.setProperty("state", state)
        if state == "loading":
            self.setText("处理中…")
            self.setEnabled(False)
        else:
            self.setText(self._original_text)
            self.setEnabled(state != "disabled")
        repolish(self)


class PrimaryButton(SecondaryButton):
    def __init__(self, text: str = "", parent=None, icon_name: str = ""):
        super().__init__(text, parent, icon_name)
        self.setProperty("primary", True)
        if icon_name:
            self.setIcon(icon(icon_name, "#FFFFFF"))


class AnimatedIconButton(SecondaryButton):
    """SVG state transition plus true point morph for compatible arrow/check paths."""
    POINTS = {"arrow": ((8, 5), (15, 12), (8, 19)), "check": ((5, 12), (10, 17), (19, 7))}

    def __init__(self, name: str, accessible_name: str, parent=None):
        super().__init__("", parent)
        self.setFixedSize(T.control_height, T.control_height)
        self.setToolTip(accessible_name)
        self.setAccessibleName(accessible_name)
        self.name = self.previous_name = name
        self._progress = 1.0
        self.animation = QVariantAnimation(self)
        self.animation.valueChanged.connect(self._animate)
        self.animation.setEasingCurve(QEasingCurve.Type.OutCubic)

    def _animate(self, value):
        self._progress = float(value)
        self.update()

    def morph_to(self, name: str) -> None:
        self.animation.stop()
        self.previous_name, self.name = self.name, name
        duration = MotionPreferences.duration(T.motion_normal)
        if not duration or not self.isVisible():
            self._progress = 1.0
            self.update()
            return
        self.animation.setDuration(duration)
        self.animation.setStartValue(0.0)
        self.animation.setEndValue(1.0)
        self.animation.start()

    def set_state(self, state: str) -> None:
        super().set_state(state)
        if state in {"success", "error", "loading"}:
            self.morph_to({"success": "check", "error": "warning", "loading": "refresh"}[state])

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = T.disabled if not self.isEnabled() else T.primary if self.property("state") == "success" else T.secondary
        rect = QRectF((self.width() - 20) / 2, (self.height() - 20) / 2, 20, 20)
        if self.previous_name in self.POINTS and self.name in self.POINTS:
            painter.translate(rect.topLeft())
            painter.scale(20 / 24, 20 / 24)
            points = [(a[0] + (b[0]-a[0])*self._progress, a[1] + (b[1]-a[1])*self._progress)
                      for a, b in zip(self.POINTS[self.previous_name], self.POINTS[self.name])]
            path = QPainterPath(QPointF(*points[0]))
            for point in points[1:]:
                path.lineTo(QPointF(*point))
            painter.setPen(QPen(QColor(color), 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.drawPath(path)
        else:
            for name, opacity in [(self.previous_name, 1-self._progress), (self.name, self._progress)]:
                if opacity > 0:
                    painter.setOpacity(opacity)
                    QSvgRenderer(QByteArray(svg_bytes(name, color))).render(painter, rect)


class ModernLineEdit(QLineEdit):
    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.setMinimumHeight(T.control_height)
        self.setClearButtonEnabled(True)
        self.setMinimumWidth(0)

    def set_validation(self, state: str, message: str = "") -> None:
        self.setProperty("validation", state)
        self.setToolTip(message)
        self.setAccessibleDescription(message)
        repolish(self)


class ModernComboBox(QComboBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(T.control_height)
        self.setMinimumContentsLength(4)
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)


class MonthComboBox(ModernComboBox):
    """目标月份下拉：01~12 选一个（用户 2026-12-05 要求三个应用统一改成选择，不再手打）。

    保留原来月份输入框的 text() / setText() / textChanged / editingFinished，调用方不用改。
    """
    textChanged = Signal(str)
    editingFinished = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        from PySide6.QtCore import QRegularExpression
        from PySide6.QtGui import QRegularExpressionValidator
        self.addItems([f"{m:02d}" for m in range(1, 13)])
        # 能下拉选也能直接输入（用户 2026-12-05）
        self.setEditable(True)
        self.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.lineEdit().setValidator(QRegularExpressionValidator(QRegularExpression(r"(0?[1-9]|1[0-2])?")))
        self.lineEdit().setClearButtonEnabled(False)
        self.currentTextChanged.connect(self.textChanged)
        self.activated.connect(lambda *_: self.editingFinished.emit())
        self.lineEdit().editingFinished.connect(self.editingFinished)

    def text(self) -> str:
        return self.currentText()

    def setText(self, value) -> None:
        try:
            month = int(str(value).strip())
        except (TypeError, ValueError):
            return
        if 1 <= month <= 12:
            self.setCurrentIndex(month - 1)


class PeriodComboBox(ModernComboBox):
    """申报周期：按 1~12 个月选（用户 2026-12-05：不用「月报 / 季报」这些名称）。

    currentText() / setCurrentText() 仍读写配置里存的值（月报、季报、每四个月、半年报、年报、N个月），
    调用方和日期规则都不用改；界面上显示的是「N 个月」。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        for months in range(1, 13):
            self.addItem(f"{months} 个月", months)

    def currentText(self) -> str:
        from ..domain import period_from_months
        months = self.currentData()
        return period_from_months(int(months)) if months else ""

    def setCurrentText(self, value: str) -> None:
        from ..domain import period_months
        self.setCurrentIndex(period_months(value) - 1)


class RuleField(QWidget):
    """Keep table editors alive without letting QTableWidget unhide irrelevant fields."""
    def __init__(self, editor: QWidget):
        super().__init__()
        self.editor = editor
        self.stack = QStackedLayout(self)
        self.stack.setContentsMargins(4, 2, 4, 2)
        caption = QLabel("—")
        caption.setStyleSheet(f"color:{T.disabled};background:transparent;")
        self.stack.addWidget(caption)
        self.stack.addWidget(editor)

    def set_mode(self, required: bool):
        self.stack.setCurrentIndex(1 if required else 0)
        self.editor.setEnabled(required)

    def currentText(self):
        return self.editor.currentText()

    def setCurrentText(self, value):
        self.editor.setCurrentText(value)

    def text(self):
        return self.editor.text()

    def setText(self, value):
        self.editor.setText(value)

    def isReadOnly(self):
        return self.editor.isReadOnly()

    def isClearButtonEnabled(self):
        return self.editor.isClearButtonEnabled()


class ModernDateInput(QDateEdit):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setMinimumHeight(T.control_height)
        self.setCalendarPopup(True)


class ModernScrollBar(QScrollBar):
    def __init__(self, orientation=Qt.Orientation.Vertical, parent=None):
        super().__init__(orientation, parent)
        self.setAccessibleName("滚动内容")


class ModernTable(QTableWidget):
    def __init__(self, headers: list[str], parent=None, editable: bool = False):
        super().__init__(0, len(headers), parent)
        self.setHorizontalHeaderLabels(headers)
        self.setAlternatingRowColors(True)
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        if not editable:
            self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(T.row_height)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.horizontalHeader().setStretchLastSection(True)
        self.horizontalHeader().setMinimumSectionSize(45)
        self.setHorizontalScrollBar(ModernScrollBar(Qt.Orientation.Horizontal, self))
        self.setVerticalScrollBar(ModernScrollBar(parent=self))
        self.empty_label = QLabel("暂无数据", self.viewport())
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setStyleSheet(f"color:{T.secondary}; background:transparent; border:none;")
        self.empty_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._empty_text="暂无数据\n\n先扫描发票，或调整筛选条件后再回来"

    def set_empty_text(self, text: str):
        self._empty_text=text
        self.empty_label.setText(text)

    def setRowCount(self, count: int):
        super().setRowCount(count)
        if hasattr(self, "empty_label"):
            self.empty_label.setText(self._empty_text)
            self.empty_label.setVisible(count == 0)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.empty_label.setGeometry(self.viewport().rect())

    def filter_text(self, text: str, columns: list[int] | None = None) -> None:
        key = text.strip().casefold()
        for row in range(self.rowCount()):
            values = [self.item(row, col).text() for col in (columns or list(range(self.columnCount()))) if self.item(row, col)]
            self.setRowHidden(row, key not in " ".join(values).casefold())
        shown=any(not self.isRowHidden(row) for row in range(self.rowCount()))
        self.empty_label.setText("没有符合筛选条件的结果" if self.rowCount() else self._empty_text)
        self.empty_label.setVisible(not shown)


class StatusIndicator(QLabel):
    def __init__(self, text: str, tone: str = "neutral", parent=None):
        super().__init__(parent)
        self.set_status(text, tone)
        self.setMinimumHeight(26)

    def set_status(self, text: str, tone: str = "neutral"):
        colors = {"success": (T.success, T.success_soft), "error": (T.error, T.error_soft),
                  "warning": (T.warning, T.warning_soft), "primary": (T.primary, T.primary_soft)}
        fg, bg = colors.get(tone, (T.secondary, T.hover))
        self.setText(text)
        self.setAccessibleName(text)
        self.setStyleSheet(f"color:{fg}; background:{bg}; border-radius:5px; padding:3px 8px; font-size:12px;")
        self.setToolTip(text)


class ProgressIndicator(QProgressBar):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setRange(0, 100)
        self.setValue(0)
        self.setTextVisible(False)
        self.setAccessibleName("任务执行进度")


class ToggleSwitch(QAbstractButton):
    """Keyboard operable switch; compatible isChecked/toggled API with old controls."""
    def __init__(self, checked: bool = False, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setFixedSize(100, T.control_height)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._position = float(checked)
        self.animation = QPropertyAnimation(self, b"position", self)
        curve = QEasingCurve(QEasingCurve.Type.OutBack)
        curve.setOvershoot(0.35)
        self.animation.setEasingCurve(curve)
        self.toggled.connect(self._change)
        self._set_description(checked)

    def _set_description(self, checked):
        self.setAccessibleName((self.property("group") or "") + (" 已启用" if checked else " 已禁用"))
        self.setToolTip("启用原分组；票面 Code 优先，无票面 Code 时不生成 GSCode" if checked else "票面 Code 优先；确认无 Code 后才使用替代分组与连续 GSCode")

    def _change(self, checked):
        self._set_description(checked)
        self.animation.stop()
        duration = MotionPreferences.duration(T.motion_spring)
        if not duration or not self.isVisible():
            self.position = float(checked)
            return
        self.animation.setDuration(duration)
        self.animation.setStartValue(self._position)
        self.animation.setEndValue(float(checked))
        self.animation.start()

    def _get_position(self):
        return self._position

    def _set_position(self, value):
        self._position = float(value)
        self.update()

    position = Property(float, _get_position, _set_position)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        color = T.primary_pressed if self.isDown() else T.primary_hover if self.underMouse() else T.primary
        p.setBrush(QColor(color if self.isChecked() and self.isEnabled() else "#C5CAD3"))
        p.drawRoundedRect(QRectF(3, 8, 34, 20), 10, 10)
        p.setBrush(QColor("white"))
        p.drawEllipse(QRectF(6 + 14*self._position, 11, 14, 14))
        p.setPen(QColor(T.text if self.isEnabled() else T.disabled))
        p.drawText(QRectF(45, 0, 55, 36), Qt.AlignmentFlag.AlignVCenter, "已启用" if self.isChecked() else "已禁用")
        if self.hasFocus():
            p.setPen(QPen(QColor(T.primary), 1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(1, 3, 98, 30), 7, 7)


class NavigationItem(QPushButton):
    def __init__(self, text: str, icon_name: str, parent=None):
        super().__init__(text, parent)
        self.full_text = text
        self.icon_name = icon_name
        self.setCheckable(True)
        self.setMinimumHeight(42)
        self.setIcon(icon(icon_name))
        self.setIconSize(QSize(19, 19))
        self.setAccessibleName(text)
        self.setToolTip(text)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.set_compact(False)

    def set_compact(self, compact: bool):
        self.setText("" if compact else self.full_text)
        self.setStyleSheet(f"QPushButton{{text-align:center; border:0; padding:0 12px; background:transparent; color:{T.secondary};}} QPushButton:hover{{background:{T.hover};}} QPushButton:checked{{background:{T.primary_soft}; color:{T.primary};}} QPushButton:focus{{border:1px solid {T.primary};}}")


class NavigationList(QListWidget):
    def __init__(self, entries: list[tuple[str, str]], parent=None):
        super().__init__(parent)
        self.buttons = []
        self.setStyleSheet("QListWidget{border:0;background:transparent;outline:0;} QListWidget::item{border:0;background:transparent;}")
        self.setSpacing(3)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        for index, (text, name) in enumerate(entries):
            item = QListWidgetItem()
            item.setSizeHint(QSize(180, 45))
            self.addItem(item)
            control = NavigationItem(text, name)
            control.clicked.connect(lambda checked=False, i=index: self.setCurrentRow(i))
            self.setItemWidget(item, control)
            self.buttons.append(control)
        self.currentRowChanged.connect(self._select)

    def _select(self, index):
        for row, control in enumerate(self.buttons):
            control.setChecked(row == index)

    def set_compact(self, compact: bool):
        for row,control in enumerate(self.buttons):
            self.item(row).setSizeHint(QSize(40 if compact else 180,45))
            control.setFixedWidth(40 if compact else 190)
            control.set_compact(compact)


class ToastNotification(QFrame):
    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("toast")
        self.setAccessibleName("操作反馈")
        self.text = QLabel()
        self.text.setWordWrap(True)
        self.badge = StatusIndicator("提示")
        close = AnimatedIconButton("close", "关闭提示")
        close.clicked.connect(self.hide)
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 10, 8, 10)
        row.addWidget(self.badge)
        row.addWidget(self.text, 1)
        row.addWidget(close)
        self.dismiss = QTimer(self)
        self.dismiss.setSingleShot(True)
        self.dismiss.timeout.connect(self.hide)
        self.animation = QPropertyAnimation(self, b"pos", self)
        self.animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.hide()

    def notify(self, message: str, tone: str = "success"):
        self.text.setText(message)
        self.badge.set_status({"success":"已完成", "error":"请检查", "warning":"待核实"}.get(tone,"提示"), tone)
        self.setFixedWidth(min(480, max(270, self.parentWidget().width()-32)))
        self.adjustSize()
        end = self.parentWidget().rect().bottomRight() - self.rect().bottomRight()
        end.setX(end.x()-16)
        end.setY(end.y()-38)
        self.move(end)
        self.show()
        self.raise_()
        duration = MotionPreferences.duration(T.motion_normal)
        if duration:
            self.animation.stop()
            self.animation.setDuration(duration)
            self.animation.setStartValue(end + QPointF(0, 8).toPoint())
            self.animation.setEndValue(end)
            self.animation.start()
        # 2026-11-21 用户要求：提示条不自动消失，必须人工点 × 才关。
        # 自动消失会让人在最小化/离开座位时错过告警。
        self.dismiss.stop()


class ModernDialog(QDialog):
    def __init__(self, title: str, message: str, confirm_text: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setMinimumWidth(360)
        self.resize(440, 220)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 20)
        heading = QLabel(title)
        heading.setObjectName("sectionTitle")
        body = QLabel(message)
        body.setWordWrap(True)
        layout.addWidget(heading)
        layout.addWidget(body, 1)
        row = QHBoxLayout()
        row.addStretch()
        cancel = SecondaryButton("取消")
        cancel.clicked.connect(self.reject)
        proceed = PrimaryButton(confirm_text)
        proceed.clicked.connect(self.accept)
        row.addWidget(cancel)
        row.addWidget(proceed)
        layout.addLayout(row)
        cancel.setFocus()

    @classmethod
    def confirm(cls, parent, title: str, message: str, confirm_text: str = "确认重新排队") -> bool:
        return cls(title, message, confirm_text, parent).exec() == QDialog.DialogCode.Accepted


class TopNav(QWidget):
    """顶部导航：接口与 NavigationList 保持一致，全项目 15 处 setCurrentRow 无需改。"""

    currentRowChanged = Signal(int)

    def __init__(self, labels: list[str], parent=None):
        super().__init__(parent)
        self.setObjectName("topnav")
        self.buttons: list[QPushButton] = []
        self.badges: dict[int, QLabel] = {}
        self._row = -1
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(2)
        for index, label in enumerate(labels):
            holder = QWidget()
            box = QHBoxLayout(holder)
            box.setContentsMargins(0, 0, 0, 0)
            box.setSpacing(4)
            button = QPushButton(label)
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setProperty("topnav", True)
            button.setAccessibleName(f"导航：{label}")
            button.clicked.connect(lambda _=False, i=index: self.setCurrentRow(i))
            box.addWidget(button)
            badge = QLabel()
            badge.setObjectName("navBadge")
            badge.hide()
            box.addWidget(badge)
            row.addWidget(holder)
            self.buttons.append(button)
            self.badges[index] = badge
        row.addStretch()

    def setCurrentRow(self, index: int) -> None:
        index = int(index)
        if index == self._row:
            return
        self._row = index
        for row, button in enumerate(self.buttons):
            button.setChecked(row == index)
        self.currentRowChanged.emit(index)

    def currentRow(self) -> int:
        return self._row

    def set_compact(self, compact: bool) -> None:
        # 顶部导航不收缩成图标：文字本身很短，收起反而认不出
        return

    def set_badge(self, index: int, count: int) -> None:
        badge = self.badges.get(index)
        if badge is None:
            return
        badge.setText(str(count))
        badge.setVisible(count > 0)

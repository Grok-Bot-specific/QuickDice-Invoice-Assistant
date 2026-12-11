"""右下角悬浮条：主窗口最小化后仍能看到录票进度，并能暂停 / 终止。

为什么单独做一个无边框置顶小窗：录票时主窗口必须最小化，否则会挡住 ERP 的
坐标点击；但用户因此完全看不到进度，出了事只能等。悬浮条放在屏幕右下角
（实测那块区域不挡任务栏），显示当前步骤并提供暂停 / 终止。

配色跟随应用主题（暖有机：暖白卡面 #FFFCF6 / 橄榄绿 #5C7A52 / 暖墨 #2E2A24），
不另搞一套深色。
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QPushButton,
                               QVBoxLayout, QWidget)


class FloatBar(QWidget):
    pause_clicked = Signal()
    stop_clicked = Signal()

    def __init__(self):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        # 无边框 + 透明底 + 自绘背景，圆角外才不会露出黑角
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setObjectName("floatBar")
        self.setFixedWidth(500)
        self.setStyleSheet("""
            QWidget#floatBar { background: #FFFFFF; border: 1px solid #DDE3EC;
                               border-radius: 8px; }
            QLabel#floatTitle { color:#1A365D; font-size:13px; font-weight:700; }
            QLabel#floatStep { color:#5A6B82; font-size:12px; }
            QPushButton { color:#1E293B; background:#FFFFFF; border:1px solid #CBD5E1;
                          border-radius:6px; padding:3px 12px; font-size:12px;
                          min-height:24px; max-height:24px; }
            QPushButton:hover { background:#EFF6FF; border-color:#93C5FD; color:#2563EB; }
            QPushButton:pressed { background:#DBEAFE; }
            QPushButton#floatStop { color:#FFFFFF; background:#DC2626; border:1px solid #DC2626; }
            QPushButton#floatStop:hover { background:#B91C1C; border-color:#B91C1C; color:#FFFFFF; }
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 9, 12, 9)
        layout.setSpacing(4)
        # 标题与两个按钮同一行，按钮靠右
        top = QHBoxLayout()
        top.setSpacing(8)
        self.title = QLabel("录票进行中")
        self.title.setObjectName("floatTitle")
        top.addWidget(self.title)
        top.addStretch()
        self.pause_btn = QPushButton("暂停录票")
        self.pause_btn.clicked.connect(lambda: self.pause_clicked.emit())
        self.stop_btn = QPushButton("终止录票")
        self.stop_btn.setObjectName("floatStop")
        self.stop_btn.clicked.connect(lambda: self.stop_clicked.emit())
        top.addWidget(self.pause_btn)
        top.addWidget(self.stop_btn)
        layout.addLayout(top)
        self.step = QLabel("准备中…")
        self.step.setObjectName("floatStep")
        self.step.setWordWrap(False)
        layout.addWidget(self.step)
        # 柔和投影，和白色 ERP / 主窗口区分开，又不刺眼
        try:
            from PySide6.QtGui import QColor
            from PySide6.QtWidgets import QGraphicsDropShadowEffect
            shadow = QGraphicsDropShadowEffect(self)
            shadow.setBlurRadius(20)
            shadow.setOffset(0, 3)
            shadow.setColor(QColor(70, 58, 38, 80))
            self.setGraphicsEffect(shadow)
        except Exception:
            pass
        self.adjustSize()

    def show_at_corner(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is None:
            self.show()
            self._set_topmost()
            return
        area = screen.availableGeometry()
        self.adjustSize()
        x = area.right() - self.width() - 16
        y = area.bottom() - self.height() - 16
        self.move(max(area.left(), x), max(area.top(), y))
        self.show()
        self.raise_()
        self._set_topmost()

    def _set_topmost(self) -> None:
        """Windows 上 Qt 的置顶会被刚激活的 ERP 抢回去，用 SetWindowPos 钉死。"""
        try:
            import ctypes
            HWND_TOPMOST = -1
            SWP_NOSIZE, SWP_NOMOVE, SWP_SHOWWINDOW = 0x0001, 0x0002, 0x0040
            ctypes.windll.user32.SetWindowPos(
                int(self.winId()), HWND_TOPMOST, 0, 0, 0, 0,
                SWP_NOSIZE | SWP_NOMOVE | SWP_SHOWWINDOW)
        except Exception:
            pass

    def update_step(self, text: str) -> None:
        text = (text or "").strip()
        # [perf] 是耗时统计，不是步骤，不往悬浮条上放
        if not text or text.startswith("[perf]"):
            return
        self.step.setText(text[:68] + ("…" if len(text) > 68 else ""))

    def set_paused(self, paused: bool) -> None:
        self.pause_btn.setText("继续录票" if paused else "暂停录票")
        self.title.setText("已暂停" if paused else "录票进行中")

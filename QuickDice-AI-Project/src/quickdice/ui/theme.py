"""Light-only token style. No third-party theme package or decorative effects."""
from .tokens import TOKENS as T

STYLE = f"""
QWidget {{ font-family: {T.font_family}; font-size: {T.font_body}px; color: {T.text}; }}
QMainWindow, #workspace, #page {{ background: {T.background}; }}
#appHeader {{ background: {T.surface}; border-bottom: 1px solid {T.border}; }}
#brandLogo {{ background: {T.primary}; border-radius: 4px; }}
#headerStatus {{ background: transparent; }}
#companyChip {{ background: transparent; border: 1px solid transparent; color: {T.text};
    font-weight: 600; padding: 0 10px; max-height: 30px; }}
#companyChip:hover {{ background: {T.hover}; border-color: {T.border}; }}
#accountDot {{ background: {T.success}; border-radius: 3px; }}
#accountDot[tone="error"] {{ background: {T.error}; }}
#accountDot[tone="warning"] {{ background: {T.warning}; }}
#navBadge {{ background: {T.error}; color: white; border-radius: 7px; padding: 0 5px;
            font-size: 11px; min-width: 14px; max-height: 15px; }}
QPushButton[topnav="true"] {{ background: transparent; border: none; border-radius: 8px;
    padding: 0 14px; min-height: 31px; max-height: 31px; color: {T.secondary}; font-weight: 500; }}
QPushButton[topnav="true"]:hover {{ background: {T.hover}; color: {T.text}; }}
QPushButton[topnav="true"]:checked {{ background: {T.primary_soft}; color: {T.primary}; font-weight: 600; }}
QPushButton[topnav="true"]:focus {{ border: 1px solid {T.primary}; }}
#brand {{ font-size: 21px; font-weight: 700; color: #1A365D; }}
#brandSub, #subtitle, #muted {{ color: {T.secondary}; font-size: {T.font_small}px; }}
#subtitle {{ color: {T.secondary}; }}
#pageTitle {{ font-size: 20px; font-weight: 700; color: #1A365D; }}
#sectionTitle {{ font-size: {T.font_section}px; font-weight: 600; color: #1A365D; }}
#surface, #metric, QGroupBox {{ background: {T.surface}; border: 1px solid {T.border}; border-radius: {T.radius_large}px; }}
QGroupBox {{ margin-top: 10px; padding: 16px 12px 12px; font-weight: 600; color: #1A365D; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 12px; padding: 0 5px; }}
#metricValue {{ font-size: 26px; font-weight: 700; color: #1A365D; }}
#metricLabel {{ color: {T.secondary}; }}
#inlineFeedback {{ background: {T.primary_soft}; border-radius: 6px; padding: 8px 12px; color: {T.primary}; }}
#inlineFeedback[tone="success"] {{ background: {T.success_soft}; color: {T.success}; }}
#inlineFeedback[tone="error"] {{ background: {T.error_soft}; color: {T.error}; }}
#inlineFeedback[tone="warning"] {{ background: {T.warning_soft}; color: {T.warning}; }}
QPushButton {{ background: {T.surface}; border: 1px solid #CBD5E1; border-radius: {T.radius}px; padding: 3px 12px; min-height: 26px; color: {T.text}; font-weight: 500; }}
QPushButton:hover {{ background: {T.hover}; border-color: #93C5FD; }}
QPushButton:pressed {{ background: #DBEAFE; }}
QPushButton:focus {{ border: 2px solid {T.primary}; }}
QPushButton[primary="true"] {{ background: {T.primary}; border: 1px solid {T.primary}; color: white; font-weight: 600; }}
QPushButton[primary="true"]:hover {{ background: {T.primary_hover}; border-color: {T.primary_hover}; }}
QPushButton[primary="true"]:pressed {{ background: {T.primary_pressed}; border-color: {T.primary_pressed}; }}
QPushButton[state="success"] {{ border-color: {T.success}; }}
QPushButton[state="error"] {{ border-color: {T.error}; }}
QPushButton:disabled {{ background: #E2E8F0; color: {T.disabled}; border-color: #CBD5E1; }}
QToolButton[menuBtn="true"] {{ background: {T.surface}; border: 1px solid #CBD5E1; border-radius: {T.radius}px; padding: 3px 12px; min-height: 26px; color: {T.text}; font-weight: 500; }}
QToolButton[menuBtn="true"]:hover {{ background: {T.hover}; border-color: #93C5FD; }}
QToolButton[menuBtn="true"]::menu-indicator {{ image: none; width: 0px; }}
QMenu {{ background: {T.surface}; border: 1px solid #CBD5E1; border-radius: 6px; padding: 4px; }}
QMenu::item {{ padding: 6px 16px; border-radius: 4px; color: {T.text}; }}
QMenu::item:selected {{ background: {T.primary_soft}; color: {T.primary}; }}
QMenu::separator {{ height: 1px; background: {T.border}; margin: 4px 8px; }}
QLineEdit, QComboBox, QDateEdit, QSpinBox {{ background: {T.surface}; border: 1px solid #CBD5E1; border-radius: 5px; padding: 2px 8px; min-height: 26px; selection-background-color: {T.primary_soft}; selection-color: {T.text}; }}
QLineEdit:hover, QComboBox:hover, QDateEdit:hover {{ border-color: #93C5FD; }}
QLineEdit:focus, QComboBox:focus, QDateEdit:focus, QSpinBox:focus {{ border: 2px solid {T.primary}; }}
QLineEdit[validation="error"], QComboBox[validation="error"] {{ border-color: {T.error}; }}
QLineEdit[validation="success"] {{ border-color: {T.success}; }}
QLineEdit:disabled, QComboBox:disabled, QDateEdit:disabled {{ background: #F1F5F9; color: {T.disabled}; border-color: {T.border}; }}
QComboBox::drop-down, QDateEdit::drop-down {{ border: none; width: 22px; }}
QComboBox QAbstractItemView {{ background: white; selection-background-color: {T.primary_soft}; selection-color: {T.text}; border: 1px solid #CBD5E1; padding: 4px; }}
QTableWidget, QTreeWidget {{ background: {T.surface}; alternate-background-color: #F8FAFC; border: 1px solid {T.border}; border-radius: {T.radius}px; gridline-color: #EDF2F7; selection-background-color: {T.primary_soft}; selection-color: {T.text}; outline: none; }}
QTableWidget::item, QTreeWidget::item {{ padding: 3px 8px; border-bottom: 1px solid #EDF2F7; }}
QTableWidget::item:selected, QTreeWidget::item:selected {{ background: {T.primary_soft}; color: {T.text}; }}
QTableWidget::item:hover, QTreeWidget::item:hover {{ background: #F1F5F9; }}
QHeaderView::section {{ background: #F1F5F9; color: #334155; font-size: 12px; font-weight: 600; padding: 6px 8px; border: none; border-bottom: 1px solid #CBD5E1; }}
QPlainTextEdit {{ background: {T.surface}; border: 1px solid {T.border}; border-radius: {T.radius}px; padding: 6px 8px; font-size: 12px; selection-background-color: {T.primary_soft}; }}
QProgressBar {{ background: #E2E8F0; border: none; border-radius: 3px; min-height: 6px; max-height: 6px; }}
QProgressBar::chunk {{ background: {T.primary}; border-radius: 3px; }}
QSplitter::handle {{ background: #CBD5E1; width: 5px; }}
QSplitter::handle:hover {{ background: {T.primary}; }}
QScrollArea {{ border: none; background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 9px; margin: 2px; }}
QScrollBar:horizontal {{ background: transparent; height: 9px; margin: 2px; }}
QScrollBar::handle {{ background: #CBD5E1; border-radius: 3px; min-height: 24px; min-width: 24px; }}
QScrollBar::handle:hover {{ background: #94A3B8; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QTabWidget::pane {{ border: none; }}
QTabBar::tab {{ background: transparent; color: {T.secondary}; padding: 7px 12px; border-bottom: 2px solid transparent; }}
QTabBar::tab:selected {{ color: {T.primary}; border-bottom-color: {T.primary}; font-weight: 600; }}
QTabBar::tab:hover {{ background: {T.primary_soft}; }}
QCheckBox {{ spacing: 6px; }}
QStatusBar {{ background: {T.surface}; color: {T.secondary}; border-top: 1px solid {T.border}; font-size: 11px; }}
QToolTip {{ background: {T.text}; color: white; padding: 5px 8px; border: none; border-radius: 4px; }}
QDialog, QMessageBox {{ background: {T.surface}; color: {T.text}; }}
QMessageBox QLabel {{ color: {T.text}; font-size: 13px; }}
#toast {{ background: {T.surface}; border: 1px solid #CBD5E1; border-left: 3px solid {T.primary}; border-radius: {T.radius_large}px; }}
"""

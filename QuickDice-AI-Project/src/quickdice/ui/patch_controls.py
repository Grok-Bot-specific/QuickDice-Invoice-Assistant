"""Small presentation-only controls for the a4 patch."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget,QTabWidget,QGridLayout
from .tokens import TOKENS as T


class BorderedTabs(QTabWidget):
    def __init__(self,parent=None):
        super().__init__(parent);self.setStyleSheet('QTabWidget::tab-bar { alignment:center; }')
        bar=self.tabBar();bar.setExpanding(False);bar.setDrawBase(False);bar.setUsesScrollButtons(True);bar.setElideMode(Qt.TextElideMode.ElideNone)
        bar.setStyleSheet(f'''QTabBar{{background:{T.surface};border:1px solid {T.border};border-radius:10px;padding:3px;}}
        QTabBar::tab{{background:{T.surface};color:{T.secondary};border:1px solid {T.border};border-radius:8px;margin:3px;padding:8px 14px;}}
        QTabBar::tab:selected{{background:{T.primary_soft};color:{T.primary};border:1px solid {T.primary};}}
        QTabBar::tab:hover{{background:{T.hover};}}''')


class ResponsiveDateForm(QWidget):
    def __init__(self,fields,save):
        super().__init__();self.fields=fields;self.save=save;self.grid=QGridLayout(self);self.grid.setContentsMargins(0,0,0,0);self.grid.setSpacing(8);self.count=0
        self.arrange()
    def resizeEvent(self,event):super().resizeEvent(event);self.arrange()
    def arrange(self):
        columns=5 if self.width()>=1000 else 3 if self.width()>=680 else 2
        if columns==self.count:return
        self.count=columns
        while self.grid.count():self.grid.takeAt(0)
        from PySide6.QtWidgets import QLabel
        if not hasattr(self,'labels'):
            self.labels=[QLabel(label) for label,_ in self.fields]
        for index,((label,control),caption) in enumerate(zip(self.fields,self.labels)):
            control.setMinimumWidth(0);control.setMaximumWidth(16777215)
            row,col=divmod(index,columns);self.grid.addWidget(caption,row*2,col);self.grid.addWidget(control,row*2+1,col)
        row,col=divmod(4,columns);self.grid.addWidget(self.save,row*2+1,col)
        for i in range(5):self.grid.setColumnStretch(i,1 if i<columns else 0)

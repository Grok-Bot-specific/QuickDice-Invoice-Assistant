from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget,QHBoxLayout,QVBoxLayout,QLabel
from .components import SecondaryButton,PrimaryButton
from .navigation import Page


class CompanyTag(SecondaryButton):
    def __init__(self,window):
        super().__init__('未选择公司');self.window=window;self.full='未选择公司'
        self.setMinimumWidth(0);self.setMaximumWidth(650);self.clicked.connect(lambda:window.nav.setCurrentRow(Page.FILES))
    def update_name(self,name):
        # 顶栏空间有限：只显示公司名，完整信息放 tooltip
        self.full=name or '未选择公司';self.setToolTip('当前公司 · '+name if name else '未选择公司');self.update_text()
    def update_text(self):self.setText(self.fontMetrics().elidedText(self.full,Qt.TextElideMode.ElideRight,max(60,self.width()-30)))
    def resizeEvent(self,event):super().resizeEvent(event);self.update_text()


class CompanySaveButton(PrimaryButton):
    def __init__(self):super().__init__('保存公司')
    def morph_to(self,name):self.set_state('success' if name=='check' else 'normal')


class WorkflowPrompt(QWidget):
    def __init__(self,window):
        super().__init__();self.window=window;outer=QVBoxLayout(self);outer.setContentsMargins(0,0,0,0)
        row=QHBoxLayout();self.steps={}
        for key,label,page in [('company','公司',Page.FILES),('folders','目录',Page.FILES),('rules','规则',Page.RULES),('agent','Agent',Page.AI)]:
            button=SecondaryButton(label);button.clicked.connect(lambda checked=False,p=page:window.nav.setCurrentRow(p));self.steps[key]=button;row.addWidget(button,1)
        outer.addLayout(row);row=QHBoxLayout();outer.addLayout(row)
        self.message=QLabel('尚未配置');self.message.setWordWrap(True);row.addWidget(self.message,1)
        self.next=SecondaryButton('前往配置文件');self.next.clicked.connect(self.navigate);row.addWidget(self.next);self.page=Page.FILES
    def navigate(self):self.window.nav.setCurrentRow(self.page)
    def show_state(self,message,page,label):self.message.setText(message);self.page=page;self.next.setText(label)
    def update_steps(self,company,folders,rules,agent):
        for key,value in [('company','公司 · 已配置' if company else '公司 · 未配置'),('folders','目录 · 已就绪' if folders else '目录 · 待配置'),('rules','规则 · 可用' if rules else '规则 · 待检查'),('agent','Agent · 已准备' if agent else 'Agent · 本地识别')]:self.steps[key].setText(value)

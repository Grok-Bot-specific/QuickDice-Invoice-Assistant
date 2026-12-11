from .navigation import Page,TITLES,page_for_title
from .workflow_state import UiState
from .folder_setup import FolderSetup


class WorkflowMixin:
    def _init_workflow(self):
        self.ui_state=UiState(self.store.path.parent/'ui-state.sqlite3')
        self.folder_setup=FolderSetup(self)
        for entry in self.path_inputs.values():entry.textEdited.connect(lambda *_:self.folder_setup.schedule())
        previous=self.ui_state.get('last_company')
        if previous is not None and any(c['id']==previous for c in self.store.companies()):
            self.company_id=previous;self._load_company_history(previous);self._load_config()
            title=self.ui_state.get('last_page',previous,'总控制台')
            self.nav.setCurrentRow(page_for_title(title))
        self._page_changed(self.nav.currentRow())
    def _page_changed(self,index):
        # 公司芯片已按用户要求移除（顶栏账套标签已有同样信息）。
        # 原来这里每次切页都 setVisible(True)，把它又显示出来，还因为脱离了
        # 布局跑到左上角遮住品牌名（2026-11-20 截图确认）。
        # 保留 update_name 调用不影响，只是不再显示。
        if hasattr(self,'ui_state') and self.company_id is not None and 0<=index<len(TITLES):
            self.ui_state.put('last_page',TITLES[index],self.company_id)
            if index==Page.INVOICES and hasattr(self.invoice_review,'item_import'):self.invoice_review.item_import.refresh()
    def _refresh_workflow(self):
        if not hasattr(self,'workflow_prompt'):return
        name=next((c['name'] for c in self.store.companies() if c['id']==self.company_id),'')
        self.company_tag.update_name(name)
        ready=bool(self.company_id and self.model_center.store.default(self.company_id))
        rules=self._rules_ready()
        self.workflow_prompt.update_steps(bool(self.company_id),hasattr(self,'folder_setup') and self.folder_setup.matches(),rules,ready)
        if self.company_id is None:
            message,page,label='尚未配置公司 · 请先设置公司和目录',Page.FILES,'前往配置文件'
        elif not hasattr(self,'folder_setup') or not self.folder_setup.matches():
            message,page,label='目录尚未准备完成 · 自动检查后即可开始',Page.FILES,'查看配置文件'
        elif not rules:
            message,page,label='业务规则需要检查 · 当前输入未就绪',Page.RULES,'查看规则模板'
        elif self.invoice_review.process or self.thread:
            message,page,label='识别进行中 · 可查看当前任务',Page.INVOICES,'查看主工作台'
        elif self.dashboard_counts['review'].text()!='0':
            message,page,label='等待人工审核 · 原始候选尚未确认',Page.INVOICES,'核对发票'
        else:
            message,page,label=('配置完成 · 默认规则可用 · AI 模型已准备' if ready else '可以开始本地识别 · 默认规则可用；云端 AI 尚未准备'),Page.AI,'查看配置 Agent'
        self.workflow_prompt.show_state(message,page,label)
        if not self.thread and not self.invoice_review.process:
            self.start_local_button.setEnabled(self.company_id is not None and hasattr(self,'folder_setup') and self.folder_setup.matches() and rules)
            self.resume_local_button.setEnabled(self.start_local_button.isEnabled())
    def _rules_ready(self):
        if self.company_id is None:return False
        from ..domain import StockRule,apply_dates
        try:
            apply_dates(self.original_date.date().toPython(),self.period.currentText(),self._target_month())
            enabled={self.stock_table.item(row,0).text() for row in range(self.stock_table.rowCount()) if self.stock_table.cellWidget(row,1).isChecked()}
            for row in range(self.stock_table.rowCount()):
                rule=StockRule(self.stock_table.item(row,0).text(),self.stock_table.cellWidget(row,1).isChecked(),self.stock_table.cellWidget(row,2).currentText(),self.stock_table.cellWidget(row,3).text())
                rule.validate()
                if not rule.enabled and rule.replacement not in enabled:return False
            return bool(self.stock_table.rowCount())
        except (ValueError,AttributeError):return False

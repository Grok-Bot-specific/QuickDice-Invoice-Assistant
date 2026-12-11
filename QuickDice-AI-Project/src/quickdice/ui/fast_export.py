"""Small dashboard integration for the existing seven-field batch service."""
import json
from hashlib import sha256
from pathlib import Path
from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QMessageBox, QTableWidgetItem
from .components import ModernDialog

class FastExportMixin:
    def _start_fast_invoices(self):
        if self.thread or self.invoice_review.process:return
        try:
            company=self._require_company()
            if not self._save_config():return
            from ..fast_batch import choose_model
            from ..batch_manifest import scan
            selected=choose_model(self.store.path.parent,company)
            config=self._current_config()
            def ready(manifest):
                self._pending_fast=(company,config,selected,manifest)
            self._start_job(lambda _:scan(config.invoice_root),ready)
        except Exception as exc:self._error(str(exc))

    def _authorize_fast_batch(self):
        args=getattr(self,'_pending_fast',None);self._pending_fast=None
        if not args:return
        company,config,selected,manifest=args
        if company!=self.company_id:return
        if not manifest.get('complete'):
            self._error('目录扫描不完整，请检查不可访问的目录');return
        # N3：平台按实际选中的模型显示，原来写死「Gemini」，选 deepseek 时也这么说
        provider={'gemini':'Gemini','deepseek':'DeepSeek'}.get(str(selected.get('provider') or '').lower(),str(selected.get('provider') or '模型平台'))
        auto=bool(getattr(config,'auto_authorize_recognition',False))
        if auto:
            # N2：配置里已一次性授权，不再弹框（全流程无人值守）；授权来源写进批次记录
            actor='配置一次性授权（允许自动识别）'
            if hasattr(self,'erp_entry'):
                self.erp_entry._log(f"[info] 已按配置自动授权识别：{manifest['pdf_count']} 张 PDF、{manifest['page_count']} 页，"
                                    f"{provider} / {selected['model']}")
        else:
            if not ModernDialog.confirm(self,'开始 AI 提取与 Excel 导出',
                f"目录：{config.invoice_root}\n共 {manifest['pdf_count']} 张 PDF、{manifest['page_count']} 页。\n模型：{provider} / {selected['model']}\n将向 {provider} 发送完整 PDF（有效缓存会复用），费用未知。\n生成 Excel 不代表财务审核完成。是否授权本批次？\n（可在配置页勾选「允许自动识别」，以后不再询问）"):return
            actor='用户在总控制台授权本批次'
        self.stop_event.clear();self._fast_running=True
        from ..fast_batch import execute
        # 单票核对抽屉「单独重新识别」：只跑这一张（用完即清，下次点 AI 识别仍是整批）
        restrict=getattr(self,'_restrict_reco',None) or None
        force=bool(getattr(self,'_force_reco',False))
        self._restrict_reco=None
        if restrict:self._force_reco=False
        self._start_job(lambda progress:execute(store=self.store,company=company,config=config,manifest=manifest,selected=selected,
            authorized=True,actor=actor,cancelled=self.stop_event.is_set,progress=progress,
            force=force,restrict_sha=restrict),self._fast_done)

    def _fast_done(self,result):
        self._fast_running=False
        count=sum('excel' in r for r in result['files'])
        self.toast.notify(f"已生成 {count} / {result['pdf_count']} 张 Excel；未标记财务审核完成")
        self.result_label.setText(f"已生成 {count} 张 Excel，其他 {result['pdf_count']-count} 张需要处理。")
        # 把最终结果留在 ERP 页面上：用户是在那里点的识别，结果不该只闪一条 toast
        files = result.get('files') or []
        total = result.get('pdf_count') or len(files)
        failed = sum(1 for r in files if str(r.get('status')) == 'failed')
        review = sum(1 for r in files if str(r.get('status')) in ('needs_attention','needs_review'))
        done = max(total - failed - review, 0)
        summary = f"识别完成：成功 {done} 张"
        if result.get('skipped_recognized'):
            # 全部已识别过：没有新请求，直接用已有结果生成录入数据（不是失败）
            summary = "本批全部已识别过，已跳过模型调用，用已有识别结果生成录入数据"
        if failed:
            summary += f"，失败 {failed} 张"
        if review:
            summary += f"，待核对 {review} 张"
        from PySide6.QtWidgets import QWidget
        for page in self.page_widgets:
            for child in page.findChildren(QWidget):
                if hasattr(child, 'finish_run'):
                    try:
                        child.finish_run(summary, files)
                    except Exception:
                        pass
                # 关键：识别结果已写进 ERP-ENTRY-DATA.json，但界面不会自己知道，
                # 必须 reload 重读，否则表格永远显示"尚无数据"、没有票可勾选
                # （2026-11-20 用户截图反馈）。
                # 关键：识别只产出 extraction.json，ERP-ENTRY-DATA.json 要靠
                # rebuild() 从预检报告生成。而「从预检报告生成数据」按钮在客户版
                # 是隐藏的，用户根本点不到，表格就永远是空的（2026-11-20 截图确认：
                # 日志显示 7 张识别成功，界面却"尚无数据 0 票"）。
                # 所以识别完成后自动生成一次录入数据，再重载表格。
                if hasattr(child, 'rebuild'):
                    try:
                        child.rebuild()
                    except Exception:
                        pass
                if hasattr(child, 'reload'):
                    try:
                        child.reload()
                    except Exception:
                        pass
        self._refresh_fast_status()

    def _pause_invoices(self):
        self.stop_event.set()
        if self.invoice_review.process:self.invoice_review.stop()
        self.statusBar().showMessage('将在当前请求结束后暂停；已完成结果保留，继续时复用')

    def _open_fast_output(self):
        if self.company_id is None:return
        root=Path(self.store.config(self.company_id).output_root)
        path=root/('company-'+sha256(str(self.company_id).encode()).hexdigest()[:16])/'QUICKDICE-EXPORT'
        if path.is_dir():QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        else:self.toast.notify('尚未生成 Excel')

    def _refresh_fast_status(self):
        if self.company_id is None:return
        self.pause_local_button.setEnabled(bool(self.thread or self.invoice_review.process))
        if self.thread:
            self.start_local_button.setEnabled(False);self.resume_local_button.setEnabled(False)
        try:
            config=self.store.config(self.company_id)
            path=Path(config.output_root)/('company-'+sha256(str(self.company_id).encode()).hexdigest()[:16])/'fast-seven/latest.json'
            if not path.is_file():return
            index=json.loads(path.read_text(encoding='utf8'))
            if str(index['company'])!=str(self.company_id) or Path(index['root']).resolve()!=Path(config.invoice_root).resolve() or index.get('simulated'):return
            rows=index['files'];generated=sum('excel' in r for r in rows);failed=sum(r['status']=='failed' for r in rows)
            self.batch_overview.show();self.batch_overview.setText(f"本批 {len(rows)} 张 · 已生成 Excel {generated} · 需要处理 {len(rows)-generated-failed} · 失败 {failed} · 未标记财务审核完成")
            self.recent_invoices.setRowCount(len(rows));self._recent_invoice_rows=rows
            self._recent_signature=[('fast-seven',str(self.company_id),r['source'],r['status']) for r in rows]
            labels={'generated':'已生成 Excel','generated_with_warnings':'已生成 Excel，附警告','needs_attention':'需要处理','failed':'失败'}
            for i,r in enumerate(rows):
                self.recent_invoices.setRowHeight(i,32)
                for col,value in enumerate((Path(r['source']).name,labels.get(r['status'],'需要处理'))):
                    item=QTableWidgetItem(value);item.setToolTip('\n'.join(r.get('excel',{}).get('warnings',[])) or r.get('error',''))
                    self.recent_invoices.setItem(i,col,item)
            if not self.thread:
                self.current_task.setText('Excel 导出结果已保存');self.task_progress_label.setText(f'{generated} / {len(rows)} 已生成')
                from .navigation import Page
                self.workflow_prompt.show_state('本批 Excel 已生成；可查看警告，财务审核尚未完成',Page.INVOICES,'查看原件（可选）')
        except (OSError,ValueError,KeyError):pass

    def _erp_preflight(self):
        try:
            company=self._require_company()
            rows=getattr(self,'_recent_invoice_rows',[])
            row=self.recent_invoices.currentRow()
            if not 0<=row<len(rows):raise ValueError('请先在最近发票中选择一张')
            record=rows[row];document=record.get('sha256')
            if not document:raise ValueError('该记录没有 PDF SHA-256')
            config=self.store.config(company)
            from ..erp.payload import load_batch_invoice
            from ..erp.preflight import check
            from ..erp.repository import ErpRepository
            from ..references import load_references
            index_path=Path(config.output_root)/('company-'+sha256(str(company).encode()).hexdigest()[:16])/'fast-seven'/'latest.json'
            if not index_path.is_file():raise ValueError('找不到当前批次索引')
            references=load_references(Path(config.reference_root)) if config.reference_root else None
            company_name=next(item['name'] for item in self.store.companies() if item['id']==company)
            loaded=load_batch_invoice(index_path=index_path,document_sha=document,company_id=company,company_name=company_name,config=config,references=references)
            issues=check(loaded['payload'],config=config,repo=ErpRepository(self.store))
            if issues:
                lines=[f'· {item.field}'+(f' / 第 {item.row} 行' if item.row else '')+f'：{item.message}' for item in issues[:12]]
                if len(issues)>12:lines.append(f'… 另有 {len(issues)-12} 项')
                message='ERP Preflight 阻断：\n'+'\n'.join(lines)+'\n\n未连接、未填写、未保存真实 ERP。'
                self.erp_status.set_status(f'ERP 预检：{len(issues)} 项阻断','warning')
            else:
                message='ERP Preflight 通过。\n真实保存仍需测试公司、已验证的 UI 选择器和逐次 --confirm-save 授权。'
                self.erp_status.set_status('ERP 预检通过','success')
            self.result_label.setText(f'ERP 预检：{len(issues)} 项阻断' if issues else 'ERP 预检通过')
            QMessageBox.information(self,'ERP 预检',message)
        except Exception as exc:self._error(str(exc))

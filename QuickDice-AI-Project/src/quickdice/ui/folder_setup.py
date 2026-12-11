"""Debounced local validation in a worker. Original/source directories are read-only."""
import os
import tempfile
from pathlib import Path
from PySide6.QtCore import QObject,QThread,QTimer,Signal
from PySide6.QtWidgets import QFileSystemModel
from ..scanner import validate_output
from ..references import load_references


def validate_folders(paths,cancelled=lambda:False):
    states={};details={};refs=None
    for key,value in paths.items():
        try:
            if cancelled():return None
            if not value.strip():raise ValueError('请选择目录')
            path=Path(value)
            if key=='output_root':
                validate_output(path,Path(paths['invoice_root']),Path(paths['reference_root']) if paths['reference_root'] else None)
                probe=path
                while not probe.exists():probe=probe.parent
                if not probe.is_dir():raise ValueError('上级路径不是目录')
                with tempfile.TemporaryFile(dir=probe):pass
                message='可用' if path.is_dir() else '运行时创建'
            else:
                if not path.is_dir():raise ValueError('目录不存在')
                with os.scandir(path) as entries:next(entries,None)
                message='目录存在'
            states[key]=('success',message)
        except (OSError,ValueError) as exc:
            message=str(exc)
            if key=='output_root' and isinstance(exc,ValueError) and '请选择' not in message:message='目录重叠或路径不安全'
            states[key]=('error',message);details[key]=str(exc)
    if states.get('reference_root',('error',))[0]=='success' and not cancelled():
        try:
            bundle=load_references(Path(paths['reference_root']))
            refs=dict(suppliers=len(bundle.suppliers),accounts=len(bundle.purchase_accounts),centers=len(bundle.cost_centers),warnings=bundle.warnings)
        except Exception:refs=dict(warnings=['资料无法完整读取，请核对文件格式和读取权限'])
    return dict(paths=paths,states=states,details=details,references=refs,valid=all(v[0]=='success' for v in states.values()))


class FolderWorker(QObject):
    finished=Signal(object)
    def __init__(self,paths):super().__init__();self.paths=paths
    def run(self):
        try:self.finished.emit(validate_folders(self.paths,lambda:QThread.currentThread().isInterruptionRequested()))
        except Exception:self.finished.emit(dict(paths=self.paths,states={},valid=False,details={'general':'目录校验未完成'}))


class FolderSetup(QObject):
    settled=Signal()
    def __init__(self,window):
        super().__init__(window);self.window=window;self.thread=None;self.worker=None;self.result=None;self.generation=0;self.pending=False;self.closing=False
        self.timer=QTimer(self);self.timer.setSingleShot(True);self.timer.setInterval(450);self.timer.timeout.connect(self.start)
        self.models={}
        for key,tree in window.directory_trees.items():
            model=QFileSystemModel(self);model.setReadOnly(True);tree.setSortingEnabled(True)
            tree.header().hide();self.models[key]=model
    def paths(self):return {k:v.text().strip() for k,v in self.window.path_inputs.items()}
    def matches(self):return bool(self.result and self.result['valid'] and self.result['paths']==self.paths())
    def schedule(self):
        self.generation+=1;self.pending=True;self.timer.start()
        if self.window.company_id is not None:self.window.ui_state.put('draft_paths',self.paths(),self.window.company_id)
        self.window.folder_feedback.setText('正在检查目录，完成后自动保存有效配置…')
    def reset(self):
        self.result=None;self.schedule()
    def start(self):
        if self.thread:self.pending=True;return
        if self.window.company_id is None:return
        self.pending=False;generation=self.generation;company=self.window.company_id
        self.run_context=(company,generation)
        thread=QThread(self);worker=FolderWorker(self.paths());worker.moveToThread(thread)
        self.thread=thread;self.worker=worker
        thread.started.connect(worker.run)
        worker.finished.connect(self.accept_result)
        worker.finished.connect(thread.quit);worker.finished.connect(worker.deleteLater)
        thread.finished.connect(self.finished);thread.finished.connect(thread.deleteLater);thread.start()
    def accept_result(self,result):self.complete(result,*self.run_context)
    def complete(self,result,company,generation):
        if not result or company!=self.window.company_id or generation!=self.generation:return
        self.result=result
        for key,(tone,message) in result['states'].items():
            self.window.path_status[key].set_status(message,tone);self.window.path_inputs[key].set_validation(tone,message)
        for key,path in result['paths'].items():
            model=self.models[key];tree=self.window.directory_trees[key]
            if path and Path(path).is_dir():
                index=model.setRootPath(path);tree.setModel(model);tree.setRootIndex(index)
                for col in range(1,model.columnCount()):tree.hideColumn(col)
                tree.setToolTip(str(Path(path).resolve()));tree.setEnabled(True);tree.show();self.window.directory_empty[key].hide()
                if key=='invoice_root' and hasattr(self.window,'_apply_invoice_order'):self.window._apply_invoice_order()  # 录票顺序 = 列表顺序（R-73）
            else:
                tree.setModel(None);tree.setEnabled(False);tree.hide()
                self.window.directory_empty[key].setText('目录将在处理时创建' if key=='output_root' and result['states'][key][0]=='success' else '请选择有效目录')
                self.window.directory_empty[key].show()
        if result['valid']:
            self.window._save_config(silent=True)
            self.window.ui_state.put('draft_paths',None,company)
            refs=result.get('references') or {};warnings=refs.get('warnings',[])
            self.window.folder_feedback.setText('三个目录已配置完成，可以进入规则模板。'+(' 参考资料有缺失，本地识别可用，匹配仍需补齐资料。' if warnings else ''))
            self.window.reference_detail.setPlainText(str(refs))
        refresh = getattr(self.window, '_refresh_directory_states', None)
        if refresh is not None:
            refresh()
        else:self.window.folder_feedback.setText('请修正标出的路径；当前输入已保留，上一份有效配置未覆盖。')
        self.window._refresh_workflow();self.settled.emit()
    def finished(self):
        self.thread=None;self.worker=None
        if self.closing:QTimer.singleShot(0,self.window.close)
        elif self.pending:self.timer.start()
    def stop(self):
        self.timer.stop()
        if self.thread:self.closing=True;self.thread.requestInterruption();return False
        return True

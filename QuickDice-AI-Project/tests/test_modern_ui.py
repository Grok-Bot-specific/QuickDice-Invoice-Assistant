"""Phase 1.5 interaction regression tests; no ERP automation."""
import json
import pytest
from PySide6.QtCore import QAbstractAnimation, QDate, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from quickdice.ui.components import AnimatedIconButton, ModernDialog, PrimaryButton, ToggleSwitch
from quickdice.ui.style import STYLE
from quickdice.ui.tokens import TOKENS
from quickdice.ui.window import MainWindow

@pytest.fixture(scope="session")
def modern_app():
    app=QApplication.instance() or QApplication([])
    if app.styleSheet()!=STYLE:app.setStyleSheet(STYLE)
    return app

@pytest.fixture
def window(modern_app,store,tmp_path):
    win=MainWindow(store,tmp_path/"demo")
    win.show()
    win._demo()
    win.dashboard_advanced.setChecked(True)
    win.rules_tabs.setCurrentIndex(2)
    modern_app.processEvents()
    yield win
    win.toast.hide()
    win.close()

def test_design_tokens_are_light_and_motion_bounded():
    assert TOKENS.background=="#F5F7FA" and TOKENS.surface=="#FFFFFF"   # 统一浅色蓝灰：与 QuickDice-AI-inspect 一致
    assert 120<=TOKENS.motion_fast<=TOKENS.motion_normal<=TOKENS.motion_spring<=220
    assert "gradient" not in STYLE.lower()

def test_stock_toggle_reveals_only_relevant_inputs(window,modern_app):
    window.nav.setCurrentRow(0)
    window.rules_tabs.setCurrentIndex(2)     # 配置页 → 打开发票编码抽屉
    modern_app.processEvents()
    switch=window.stock_table.cellWidget(1,1)
    replacement=window.stock_table.cellWidget(1,2)
    start=window.stock_table.cellWidget(1,3)
    assert switch.isChecked() and not replacement.isEnabled() and not replacement.editor.isVisible()
    switch.setFocus()
    QTest.keyClick(switch,Qt.Key.Key_Space)
    modern_app.processEvents()
    assert not switch.isChecked() and replacement.isEnabled() and replacement.editor.isVisible()
    replacement.setCurrentText("Material")
    start.setText("SRV0001")
    window._save_stock()
    row=window.store.stock_rules(window.company_id)[1]
    assert not row["enabled"] and row["replacement"]=="Material" and row["start_code"]=="SRV0001"

def test_date_preview_is_live_and_compares_original(window,modern_app):
    window.original_date.setDate(QDate(2025,12,31))
    window.target_year.setText("2026"); window.target_month_input.setText("01")   # 年月两个输入框
    modern_app.processEvents()
    assert window.date_preview.columnCount()==4
    assert window.date_preview.item(0,1).text()=="2025-12-31"
    assert window.date_preview.item(0,2).text()=="2026-01-01"
    assert window.date_preview.item(4,2).text()=="2025-12-31"
    window.period.setCurrentText("季报")
    assert window.date_preview.item(0,2).text()=="2025-12-31"

def test_paths_copy_validate_and_auto_remember(window,tmp_path,modern_app):
    window._copy_path("invoice_root")
    assert QApplication.clipboard().text()==window.path_inputs["invoice_root"].text()
    window.path_inputs["output_root"].setText(window.path_inputs["invoice_root"].text()+"/bad-results")
    window._validate_paths()
    assert window.path_status["output_root"].text()=="目录重叠"
    output=str(tmp_path/"safe-output")
    window.path_inputs["output_root"].setText(output)
    window._persist_paths()
    for _ in range(200):
        modern_app.processEvents();QTest.qWait(10)
        if window.folder_setup.matches():break
    assert window.store.config(window.company_id).output_root==output

def test_task_search_filter_and_folder_tree(window):
    window.service.scan(window.company_id,window._current_config())
    window.refresh()
    assert window.queue.rowCount()==3
    window.queue_search.setText("SIMULATED-002")
    assert [i for i in range(3) if not window.queue.isRowHidden(i)]==[1]
    window.queue_search.clear()
    window.queue_filter.setCurrentIndex(window.queue_filter.findData("SIMULATED"))
    assert all(window.queue.isRowHidden(i) for i in range(3))
    # 队列暂时离屏构建（P2 并入 ERP 页），只校验数据与筛选，不校验可见性
    root=window.folder_tree.topLevelItem(0)
    assert root.child(0).text(0)=="DEMO batch"
    assert root.child(0).child(0).childCount()==3

def test_template_error_locates_column_without_modal(window,tmp_path):
    from openpyxl import Workbook
    from quickdice.excel import HEADERS
    book=Workbook()
    book.active.append(HEADERS)
    book.active["D1"]="WRONG UOM"
    path=tmp_path/"bad-template.xlsx"
    book.save(path)
    book.close()
    window.template_input.setText(str(path))
    window._validate_template()
    assert window.template_input.property("validation")=="error"
    assert window.template_input.property("validation")=="error"
    assert window.toast.isVisible() and QApplication.activeModalWidget() is None

def test_error_feedback_is_nonblocking(window):
    window._error("本地测试错误")
    assert window.toast.text.text()=="本地测试错误"
    assert window.toast.isVisible() and QApplication.activeModalWidget() is None

def test_high_risk_requeue_requires_explicit_confirm(window,monkeypatch):
    from datetime import date
    config=window._current_config()
    window.service.scan(window.company_id,config)
    window.service.run(window.company_id,config,original_date=date(2026,9,15),inject_error="SAVE_UNCLEAR")
    window.refresh()
    window.issues_table.selectRow(0)
    task_id=window.error_task_ids[0]
    calls=[]
    monkeypatch.setattr(ModernDialog,"confirm",lambda *a,**k:calls.append(a) or False)
    window._manual_requeue()
    assert calls and window.store.task(task_id)["status"]=="PAUSED"
    monkeypatch.setattr(ModernDialog,"confirm",lambda *a,**k:True)
    window._manual_requeue()
    assert window.store.task(task_id)["status"]=="QUEUED"

def test_log_columns_search_and_details(window):
    window.store.log(window.company_id,"UNIQUE SEARCH EVENT","ERROR","TEST_ERROR",{"simulated":True})
    window.refresh_logs(force=True)
    assert window.logs_table.columnCount()==6
    window.log_search.setText("UNIQUE SEARCH")
    assert window.logs_table.rowCount()==1
    window.logs_table.selectRow(0)
    window.log_detail_toggle.setChecked(True)
    assert json.loads(window.log_detail.toPlainText())["message"]=="UNIQUE SEARCH EVENT"
    window.log_filter.setCurrentText("INFO")
    assert window.logs_table.rowCount()==0

def test_reduced_motion_jumps_to_final_state(modern_app,monkeypatch):
    monkeypatch.setenv("QUICKDICE_REDUCED_MOTION","1")
    switch=ToggleSwitch()
    switch.show()
    switch.setChecked(True)
    assert switch.position==1 and switch.animation.state()==QAbstractAnimation.State.Stopped
    button=AnimatedIconButton("arrow","继续")
    button.show()
    button.morph_to("check")
    assert button._progress==1 and button.animation.state()==QAbstractAnimation.State.Stopped
    switch.close()
    button.close()

def test_control_loading_and_error_states(modern_app):
    button=PrimaryButton("开始")
    button.set_state("loading")
    assert not button.isEnabled() and button.text()=="处理中…"
    button.set_state("error")
    assert button.isEnabled() and button.text()=="开始"
    with pytest.raises(ValueError):
        button.set_state("unknown")

@pytest.mark.parametrize("size",[(900,470),(1090,560),(1280,670),(1520,810)])
def test_compact_navigation_and_header_commands_fit(window,modern_app,size):
    window.resize(*size)
    modern_app.processEvents()
    # 顶部导航替代侧栏：品牌与 4 个导航按钮必须完整落在窗口内
    assert not hasattr(window, "sidebar")
    assert window.header.height() == 52
    for control in window.nav.buttons:
        assert window.rect().contains(control.mapTo(window, control.rect().topLeft()))
    window.nav.setCurrentRow(0);modern_app.processEvents()
    assert not window.mode_badge.isVisible()
    for control in [window.company_box,window.company_save]:
        assert window.rect().contains(control.mapTo(window,control.rect().topLeft()))
        assert window.rect().contains(control.mapTo(window,control.rect().bottomRight()))
    for index in range(4):
        window.nav.setCurrentRow(index)
        modern_app.processEvents()
        assert window.page_widgets[index].width()<=window.pages.widget(index).viewport().width()+1

def test_used_sequence_can_edit_future_version_without_changing_old_allocations(window,monkeypatch):
    from datetime import date
    config=window._current_config()
    window.service.scan(window.company_id,config)
    window.service.run(window.company_id,config,original_date=date(2026,9,15))
    window._populate_stock()
    monkeypatch.setattr(ModernDialog,'confirm',lambda *_:True)
    assert not window.stock_table.cellWidget(0,3).isReadOnly()
    before=window.store.stock_rules(window.company_id)[0]
    window.stock_table.cellWidget(0,3).setText('FUTURE-00235')
    assert window.stock_table.columnCount()==5
    window._save_stock();saved=window.store.stock_rules(window.company_id)[0]
    assert saved['start_code']=='FUTURE-00235' and saved['version']>before['version'] and saved['next_offset']==0
    with window.store.connection() as db:assert db.execute('SELECT COUNT(*) FROM code_allocations WHERE company_id=? AND code=?',(window.company_id,'FUTURE-00235')).fetchone()[0]==0


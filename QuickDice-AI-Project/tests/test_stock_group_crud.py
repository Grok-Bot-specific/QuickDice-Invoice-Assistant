"""Company-scoped group CRUD and reservation preservation, using isolated test SQLite."""
from pathlib import Path
import pytest
from PySide6.QtWidgets import QApplication
from quickdice.domain import StockRule
from quickdice.scanner import ScannedInvoice
from quickdice.storage import Store
from quickdice.ui.window import MainWindow


def test_system_defaults_can_be_archived_without_restoration_on_login(store,company):
    store.save_stock_rules(company,[],remove_missing=True)
    reopened=Store(store.path)
    assert reopened.company('TEST COMPANY')==company
    assert len(reopened.stock_rules(company))==0 and reopened.archived_stock_rule(company,'Goods')
    assert len(reopened.stock_rules(reopened.company('NEW COMPANY')))==8


def test_readd_preserves_sequence_and_historical_task_reservations(store,company,tmp_path):
    source=tmp_path/'invoice.pdf';source.write_bytes(b'explicit synthetic unit fixture')
    store.enqueue(company,tmp_path,[ScannedInvoice(source,Path('invoice.pdf'),'UNIT','unit-sha')])
    task=store.tasks(company)[0]['id']
    rules=[StockRule(r['name']) for r in store.stock_rules(company)]+[StockRule('CUSTOM UNIT',False,'Material','GS0001')]
    store.save_stock_rules(company,rules,remove_missing=True)
    assert store.allocate_stock(company,task,'1','CUSTOM UNIT')==('Material','GS0001')
    store.save_stock_rules(company,rules[:-1],remove_missing=True)
    assert store.archived_stock_rule(company,'CUSTOM UNIT')['next_offset']==1
    with pytest.raises(ValueError,match='归档'):
        store.allocate_stock(company,task,'1','CUSTOM UNIT')
    store.save_stock_rules(company,rules[:-1]+[StockRule('CUSTOM UNIT',False,'Material','GS0999')])
    assert store.allocate_stock(company,task,'1','CUSTOM UNIT')==('Material','GS0001')
    assert store.allocate_stock(company,task,'future','CUSTOM UNIT')==('Material','GS0999')
    with pytest.raises(ValueError,match='占用|使用'):store.save_stock_rules(company,rules)
    # Re-archive/restore the current version, retaining both old and future reservations.
    rules=rules[:-1]+[StockRule('CUSTOM UNIT',False,'Material','GS0999')]
    store.save_stock_rules(company,rules)
    assert store.allocate_stock(company,task,'1','CUSTOM UNIT')==('Material','GS0001')
    assert store.allocate_stock(company,task,'2','CUSTOM UNIT')==('Material','GS1000')


@pytest.fixture
def stock_window(store,company,monkeypatch):
    from quickdice.ui.components import ModernDialog
    monkeypatch.setattr(ModernDialog,'confirm',lambda *_:True)
    app=QApplication.instance() or QApplication([])
    window=MainWindow(store)
    window.company_box.setEditText('TEST COMPANY');window._activate_company()
    window.nav.setCurrentRow(1);window.rules_tabs.setCurrentIndex(2);window.show();app.processEvents()
    yield window,app
    window.close();app.processEvents()


def test_add_delete_all_groups_and_company_isolation(stock_window):
    win,app=stock_window
    other=win.store.company('OTHER COMPANY')
    # 客户版界面把库存组表压到 5 列（名称/启用/替代/GSCode/删除），删除按钮在第 4 列
    assert all(win.stock_table.cellWidget(r,4).isEnabled() for r in range(8))
    win.new_group.setText('自定义测试组');win.add_group_button.click();app.processEvents()
    assert win.stock_table.rowCount()==9
    win.stock_table.cellWidget(8,4).click();app.processEvents()
    assert win.stock_table.rowCount()==8
    win._delete_group('Goods')
    assert win.stock_table.rowCount()==7 and win.store.archived_stock_rule(win.company_id,'Goods')
    assert len(win.store.stock_rules(other))==8
    win.new_group.setText('自定义测试组');win.add_group_button.click()
    assert win.stock_table.rowCount()==8


def test_delete_keeps_unsaved_edits_to_other_groups(stock_window):
    win,_=stock_window
    win.new_group.setText('CUSTOM DELETE');win.add_group_button.click()
    win.stock_table.cellWidget(0,1).setChecked(False)
    win.stock_table.cellWidget(0,2).setCurrentText('Material')
    win.stock_table.cellWidget(0,3).setText('UNIT0001')
    win._delete_group('CUSTOM DELETE')
    goods=win.store.stock_rules(win.company_id)[0]
    assert goods['enabled']==0 and goods['replacement']=='Material' and goods['start_code']=='UNIT0001'


def test_delete_replacement_is_blocked_without_partial_changes(stock_window):
    win,_=stock_window
    win.new_group.setText('CUSTOM TARGET');win.add_group_button.click()
    win.stock_table.cellWidget(0,1).setChecked(False)
    win.stock_table.cellWidget(0,2).setCurrentText('CUSTOM TARGET')
    win.stock_table.cellWidget(0,3).setText('UNIT0001')
    win._delete_group('CUSTOM TARGET')
    assert win.stock_table.rowCount()==9
    assert win.store.archived_stock_rule(win.company_id,'CUSTOM TARGET') is None
    assert '先调整' in win.toast.text.text()


@pytest.mark.parametrize('size',[(900,470),(1080,563),(1520,810)])
def test_add_input_and_save_share_visible_action_row(stock_window,size):
    win,app=stock_window
    win.resize(*size);app.processEvents()
    win._open_stock_drawer();app.processEvents()          # 编码规则已移入抽屉
    controls=[win.save_stock_button,win.new_group,win.add_group_button]
    assert len({c.geometry().center().y() for c in controls})==1
    host=win.stock_drawer.inner_layout.parentWidget()
    assert all(host.rect().contains(c.mapTo(host,c.rect().topLeft())) for c in controls)
    win.new_group.setText('Goods');win.add_group_button.click()
    assert win.stock_table.rowCount()==8 and '不能重复' in win.toast.text.text()

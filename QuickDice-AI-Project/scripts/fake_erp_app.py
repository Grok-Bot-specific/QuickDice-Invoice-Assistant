"""Local fake purchase form for UIA adapter development.  It never touches real ERP data."""
from __future__ import annotations

import sys

from PySide6.QtWidgets import (
    QApplication, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QMainWindow,
    QMenu, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)


FIELDS = (
    "company", "supplier", "supplier_vat", "invoice_no", "invoice_date",
    "supply_date", "voucher_date", "effective_date", "due_date", "currency",
    "amount_before_tax", "vat_amount", "invoice_total", "purchase_account", "cost_center",
)


class FakeInventoryDialog(QDialog):
    """Mirror of Inventory List to Upload: stock group, paste, grid, back."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Inventory List to Upload")
        self.rows: list[list[str]] = []
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Stock Group"))
        self.stock_group = QLineEdit()
        self.stock_group.setObjectName("stock_group")
        self.stock_group.setAccessibleName("stock_group")
        layout.addWidget(self.stock_group)
        self.grid = QTableWidget(0, 7)
        self.grid.setObjectName("inventory_grid")
        self.grid.setHorizontalHeaderLabels(
            ["SlNo", "GSCode", "GSDescription", "GSUoM", "Quanti", "UnitPrice", "PlanNo"]
        )
        layout.addWidget(self.grid)
        actions = QHBoxLayout()
        self.paste_button = QPushButton("Paste from Excel")
        self.paste_button.setObjectName("paste_from_excel")
        self.upload_button = QPushButton("Upload Items")
        self.upload_button.setObjectName("upload_items_menu")
        upload_menu = QMenu(self.upload_button)
        self.push_action = upload_menu.addAction("Upload Items to VAT Purchase Voucher")
        self.push_action.triggered.connect(self._push)
        self.upload_button.setMenu(upload_menu)
        self.back_button = QPushButton("Back")
        self.back_button.setObjectName("inventory_back")
        actions.addWidget(self.paste_button)
        actions.addWidget(self.upload_button)
        actions.addWidget(self.back_button)
        layout.addLayout(actions)
        self.paste_button.clicked.connect(self._paste)
        self.back_button.clicked.connect(self.accept)
        self.pushed: list[list[str]] = []
        self.resize(860, 420)

    def _paste(self):
        text = QApplication.clipboard().text()
        self.grid.setRowCount(0)
        self.rows = []
        for raw in text.splitlines():
            if not raw.strip():
                continue
            cells = raw.split("\t")
            quantity = cells[16] if len(cells) > 16 else ""
            values = [cells[0], cells[1], cells[2], cells[3], quantity, cells[4], ""]
            index = self.grid.rowCount()
            self.grid.insertRow(index)
            for column, value in enumerate(values):
                self.grid.setItem(index, column, QTableWidgetItem(value))
            self.rows.append([cells[1], quantity, cells[4]])

    def _push(self):
        self.pushed = list(self.rows)
        self.accept()


class FakeErpWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("QuickDice ERP Pilot Test Window")
        self.setObjectName("QuickDiceERPTestWindow")
        root = QWidget()
        layout = QVBoxLayout(root)
        form = QFormLayout()
        self.edits: dict[str, QLineEdit] = {}
        for name in FIELDS:
            edit = QLineEdit()
            edit.setObjectName(name)
            edit.setAccessibleName(name)
            self.edits[name] = edit
            form.addRow(name.replace("_", " ").title(), edit)
        layout.addLayout(form)
        self.items = QTableWidget(0, 11)
        self.items.setObjectName("items")
        self.items.setHorizontalHeaderLabels([
            "#", "Item Code", "Description", "UnitRateMethod", "Qty", "Unit Price",
            "Discount", "Amount", "VAT Desc", "VAT", "Total",
        ])
        # Seed one deterministic row so the UIA read-back test can verify the grid.
        self.items.setRowCount(1)
        seed = ["1", "SKU-1", "TEST ITEM", "Fixed Rate", "2", "50.00", "0", "100.00", "VAT 15%", "7.50", "107.50"]
        for column, value in enumerate(seed):
            self.items.setItem(0, column, QTableWidgetItem(value))
        for column, width in enumerate((60, 120, 320, 140, 80, 120, 90, 110, 110, 90, 110)):
            self.items.setColumnWidth(column, width)
        layout.addWidget(self.items)
        actions = QHBoxLayout()
        self.print_button = QPushButton("Print")
        self.print_button.setObjectName("import_items")
        print_menu = QMenu(self.print_button)
        upload_action = print_menu.addAction("Upload Items from Excel")
        upload_action.triggered.connect(self._open_inventory)
        self.print_button.setMenu(print_menu)
        self.attach_button = QPushButton("Attach PDF")
        self.attach_button.setObjectName("attach_pdf")
        self.save_button = QPushButton("Save")
        self.save_button.setObjectName("save")
        self.voucher = QLabel("")
        self.voucher.setObjectName("voucher_no")
        actions.addWidget(self.print_button)
        actions.addWidget(self.attach_button)
        actions.addWidget(self.save_button)
        actions.addWidget(QLabel("Voucher No"))
        actions.addWidget(self.voucher)
        actions.addWidget(QLabel("Last Import"))
        self.last_import = QLabel("")
        self.last_import.setObjectName("last_import")
        actions.addWidget(self.last_import)
        layout.addLayout(actions)
        self.setCentralWidget(root)
        self.resize(920, 760)
        self.save_button.clicked.connect(self._save)

    def _open_inventory(self):
        dialog = FakeInventoryDialog(self)
        if dialog.exec() and dialog.rows:
            code, quantity, price = dialog.rows[0]
            self.last_import.setText(f"{code}|{quantity}|{price}")

    def _save(self):
        if not self.voucher.text():
            self.voucher.setText("FAKE-0001")


def main() -> int:
    app = QApplication(sys.argv[:1])
    window = FakeErpWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())

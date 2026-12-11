"""ERP adapter boundary.  Real writes are impossible unless selectors are verified."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from datetime import date
from decimal import Decimal
from pathlib import Path
import time
from typing import Protocol

from .inventory import build_inventory_tsv, item_lines
from .models import ErpInvoicePayload, ErpReadback
from .selectors import ErpSelectors, Selector


class ErpAdapterError(RuntimeError):
    pass


class ErpNotVerified(ErpAdapterError):
    pass


class ErpSaveUncertain(ErpAdapterError):
    pass


HEADER_FIELDS = (
    "supplier_account", "supplier_vat", "invoice_no", "invoice_date", "supply_date",
    "voucher_date", "effective_date", "due_date", "currency", "amount_before_tax",
    "vat_amount", "invoice_total", "purchase_account", "cost_center",
)


def _as_decimal(value) -> Decimal:
    try:
        return Decimal(str(value).replace(",", "").strip())
    except Exception:
        return Decimal(-1)


class ErpAdapter(Protocol):
    def connect(self, company_name: str) -> None: ...
    def find_existing(self, invoice_key: str) -> str: ...
    def open_purchase_form(self) -> None: ...
    def fill_header(self, payload: ErpInvoicePayload) -> None: ...
    def import_items(self, payload: ErpInvoicePayload) -> None: ...
    def read_back(self) -> ErpReadback: ...
    def attach_pdf(self, payload: ErpInvoicePayload) -> None: ...
    def save(self) -> str: ...
    def close(self, *, save: bool) -> None: ...
    def rollback_test_invoice(self, voucher_no: str) -> None: ...


class LiveErpDisabled:
    """Default production adapter.  Keeping this as the default is intentional."""

    def connect(self, company_name: str) -> None:
        raise PermissionError("真实 ERP 写入未启用")

    def find_existing(self, invoice_key: str) -> str:
        raise PermissionError("真实 ERP 写入未启用")

    def open_purchase_form(self) -> None:
        raise PermissionError("真实 ERP 写入未启用")

    def fill_header(self, payload: ErpInvoicePayload) -> None:
        raise PermissionError("真实 ERP 写入未启用")

    def import_items(self, payload: ErpInvoicePayload) -> None:
        raise PermissionError("真实 ERP 写入未启用")

    def read_back(self) -> ErpReadback:
        raise PermissionError("真实 ERP 写入未启用")

    def attach_pdf(self, payload: ErpInvoicePayload) -> None:
        raise PermissionError("真实 ERP 写入未启用")

    def save(self) -> str:
        raise PermissionError("真实 ERP 写入未启用")

    def close(self, *, save: bool) -> None:
        raise PermissionError("真实 ERP 写入未启用")

    def rollback_test_invoice(self, voucher_no: str) -> None:
        raise PermissionError("真实 ERP 写入未启用")


class PywinautoErpAdapter:
    """UIA adapter skeleton.  It refuses to type or click until the UI map is verified."""

    def __init__(self, selectors: ErpSelectors | None = None, *, timeout: float = 10.0,
                 test_company: bool = False, test_mode: bool = False):
        self.selectors = selectors or ErpSelectors()
        self.timeout = timeout
        self.test_company = test_company
        self.test_mode = test_mode
        self.window = None

    def _require_verified(self) -> None:
        if not self.selectors.verified:
            raise ErpNotVerified(
                "ERP UI map is not verified. Run `python -m quickdice.erp.cli probe`, fill "
                "ERP-UI-MAP.md, then set selectors.verified=true after human review."
            )

    def _desktop(self):
        self._require_verified()
        try:
            from pywinauto import Desktop
        except ImportError as exc:
            raise ErpAdapterError("pywinauto is not installed; install requirements-erp.txt in the test environment") from exc
        return Desktop(backend="uia")

    def _window(self):
        if self.window is None:
            self.window = self._desktop().window(title_re=self.selectors.window_title)
            self.window.wait("exists ready", timeout=self.timeout)
        return self.window

    def _control(self, selector: Selector):
        kwargs = {}
        if selector.title:
            kwargs["title"] = selector.title
        if selector.auto_id:
            kwargs["auto_id"] = selector.auto_id
        if selector.control_type:
            kwargs["control_type"] = selector.control_type
        if not kwargs:
            raise ErpAdapterError("ERP selector is empty")
        return self._window().child_window(**kwargs)

    def connect(self, company_name: str) -> None:
        self._require_verified()
        window = self._window()
        try:
            observed = self._control(self.selectors.company).window_text()
            if observed.strip() and observed.strip() != company_name.strip():
                raise ErpAdapterError(f"ERP 公司不匹配：{observed} != {company_name}")
        except Exception as exc:
            if isinstance(exc, ErpAdapterError):
                raise
            raise ErpAdapterError(f"无法读取 ERP 公司：{exc}") from exc
        window.set_focus()

    def find_existing(self, invoice_key: str) -> str:
        self._require_verified()
        if self.test_mode and not self.selectors.register_search.title and not self.selectors.register_search.auto_id:
            return ""
        raise ErpNotVerified("ERP register search is not implemented until the UI map is verified")

    def open_purchase_form(self) -> None:
        self._require_verified()
        self._control(self.selectors.new_invoice).click_input()

    def _set(self, selector: Selector, value: str) -> None:
        control = self._control(selector)
        try:
            control.set_edit_text(value)
        except Exception:
            control.set_text(value)

    def _date(self, value: date, fmt: str | None = None) -> str:
        return value.strftime(fmt or self.selectors.date_format)

    def fill_header(self, payload: ErpInvoicePayload) -> None:
        self._require_verified()
        values = {
            "supplier_account": payload.supplier_account,
            "supplier_vat": payload.supplier_vat,
            "invoice_no": payload.invoice_no,
            "invoice_date": self._date(payload.invoice_date, self.selectors.date_format_numeric),
            "supply_date": self._date(payload.supply_date, self.selectors.date_format_numeric),
            "voucher_date": self._date(payload.voucher_date, self.selectors.date_format_numeric),
            "effective_date": self._date(payload.effective_date, self.selectors.date_format_english),
            "due_date": self._date(payload.due_date, self.selectors.date_format_english),
            "currency": payload.currency,
            "amount_before_tax": str(payload.amount_before_tax),
            "vat_amount": str(payload.vat_amount),
            "invoice_total": str(payload.invoice_total),
            "purchase_account": payload.purchase_account,
            "cost_center": payload.cost_center,
        }
        for name, value in values.items():
            self._set(getattr(self.selectors, name), value)

    def import_items(self, payload: ErpInvoicePayload) -> None:
        self._require_verified()
        if not payload.lines:
            raise ErpAdapterError("没有可导入的商品行")
        clipboard = build_inventory_tsv(payload.lines)
        stock_group = payload.lines[0].stock_group.strip()
        self._click_menu(self.selectors.import_items, self.selectors.import_menu_item)
        inventory = self._desktop().window(title=self.selectors.inventory_window)
        inventory.wait("exists ready", timeout=self.timeout)
        if stock_group:
            self._choose_stock_group(inventory, stock_group)
        self._set_clipboard(clipboard)
        self._child(inventory, self.selectors.paste_from_excel).click_input()
        self._verify_inventory(inventory, payload)
        try:
            self._click_menu(
                self.selectors.upload_items_menu,
                self.selectors.upload_items_to_voucher,
                window=inventory,
            )
        finally:
            try:
                self._child(inventory, self.selectors.inventory_back).click_input()
            except Exception:
                pass
        readback = self.read_back()
        if len(readback.lines) != len(payload.lines):
            raise ErpAdapterError(
                f"Upload Items 未把商品推进凭证：读回 {len(readback.lines)} 行，应为 {len(payload.lines)} 行；"
                "常见原因是 Stock Group 选项在 ERP 中无法选中"
            )

    def _child(self, window, selector: Selector):
        kwargs = {}
        if selector.title:
            kwargs["title"] = selector.title
        if selector.auto_id:
            kwargs["auto_id"] = selector.auto_id
        if selector.control_type:
            kwargs["control_type"] = selector.control_type
        if not kwargs:
            raise ErpAdapterError("ERP selector is empty")
        return window.child_window(**kwargs)

    def _click_menu(self, button: Selector, item: Selector, window=None) -> None:
        control = self._child(window, button) if window is not None else self._control(button)
        self._open_menu(control)
        target = self._wait_menu_item(item)
        if target is None:
            self._open_menu(control)
            target = self._wait_menu_item(item)
        if target is None:
            raise ErpAdapterError(f"菜单项未出现：{item.title}")
        if not self._activate(target):
            try:
                target.click_input()
            except Exception as exc:
                raise ErpAdapterError(f"无法点击菜单项：{item.title}（{exc}）") from exc

    @staticmethod
    def _activate(control) -> bool:
        try:
            control.iface_invoke.Invoke()
            return True
        except Exception:
            pass
        try:
            control.click()
            return True
        except Exception:
            return False

    def _open_menu(self, control) -> None:
        try:
            control.expand()
            return
        except Exception:
            pass
        rectangle = control.rectangle()
        try:
            control.click_input(coords=(max(4, rectangle.width() - 8), rectangle.height() // 2))
            return
        except Exception:
            pass
        if not self._activate(control):
            raise ErpAdapterError("无法打开 ERP 菜单")

    def _wait_menu_item(self, item: Selector):
        deadline = time.time() + self.timeout
        while time.time() < deadline:
            try:
                return self._desktop().window(
                    title=item.title, control_type=item.control_type or "MenuItem"
                )
            except Exception:
                time.sleep(0.1)
        return None

    @staticmethod
    def _set_clipboard(text: str) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
        kernel32.GlobalLock.restype = wintypes.LPVOID
        payload = text.encode("utf-16-le") + b"\x00\x00"
        handle = kernel32.GlobalAlloc(0x0002, len(payload))
        if not handle:
            raise ErpAdapterError("无法分配剪贴板内存")
        pointer = kernel32.GlobalLock(handle)
        ctypes.memmove(pointer, payload, len(payload))
        kernel32.GlobalUnlock(handle)
        for _ in range(20):
            if user32.OpenClipboard(None):
                break
            time.sleep(0.05)
        else:
            raise ErpAdapterError("无法打开剪贴板")
        try:
            user32.EmptyClipboard()
            if not user32.SetClipboardData(13, handle):
                raise ErpAdapterError("写入剪贴板失败")
        finally:
            user32.CloseClipboard()

    def _choose_stock_group(self, inventory, group: str) -> None:
        control = self._child(inventory, self.selectors.stock_group)
        control.click_input()
        control.type_keys(group, with_spaces=True)
        control.type_keys("{ENTER}")
        observed = control.window_text().strip()
        if observed.casefold() != group.casefold():
            raise ErpAdapterError(
                f"Stock Group 未能选中：{observed or '空'} != {group}；"
                "ERP 可能暂时禁止选择该选项，已停止导入"
            )

    def _verify_inventory(self, inventory, payload: ErpInvoicePayload) -> None:
        try:
            grid = self._child(inventory, self.selectors.inventory_grid).wrapper_object()
            cells = [item.window_text().strip() for item in grid.items()
                     if getattr(item.element_info, "control_type", "") == "DataItem"]
        except Exception as exc:
            raise ErpAdapterError(f"无法读取 Inventory 表格：{exc}") from exc
        if len(cells) < 6:
            raise ErpAdapterError("Inventory 表格没有粘贴结果")
        expected = payload.lines[0]
        code, quantity, price = cells[1], cells[4], cells[5]
        if code != expected.code.strip():
            raise ErpAdapterError(f"Inventory Code 不匹配：{code} != {expected.code}")
        if _as_decimal(quantity) != _as_decimal(expected.quantity):
            raise ErpAdapterError(f"Inventory 数量不匹配：{quantity} != {expected.quantity}")
        if _as_decimal(price) != _as_decimal(expected.unit_price):
            raise ErpAdapterError(f"Inventory 单价不匹配：{price} != {expected.unit_price}")

    def read_back(self) -> ErpReadback:
        self._require_verified()
        names = HEADER_FIELDS
        header = {}
        for name in names:
            try:
                header[name] = self._control(getattr(self.selectors, name)).window_text().strip()
            except Exception:
                header[name] = ""
        voucher = ""
        try:
            voucher = self._control(self.selectors.voucher_no).window_text().strip()
        except Exception:
            pass
        lines = []
        try:
            grid = self._control(self.selectors.item_grid).wrapper_object()
            cells = []
            for item in grid.items():
                if getattr(item.element_info, "control_type", "") != "DataItem":
                    continue
                try:
                    pattern = item.iface_grid_item
                    cells.append((pattern.CurrentRow, pattern.CurrentColumn, item.window_text()))
                except Exception:
                    continue
            lines = item_lines(cells)
        except Exception:
            pass
        return ErpReadback(header=header, lines=tuple(lines), voucher_no=voucher)

    def attach_pdf(self, payload: ErpInvoicePayload) -> None:
        self._require_verified()
        if not payload.source_pdf or not Path(payload.source_pdf).is_file():
            raise ErpAdapterError("找不到 PDF 附件")
        self._click_menu(self.selectors.attach_pdf, self.selectors.attach_menu_item)
        dialog = self._desktop().window(title=self.selectors.file_dialog)
        dialog.wait("exists ready", timeout=self.timeout)
        name = self._child(dialog, self.selectors.file_name_field)
        name.wait("exists ready", timeout=self.timeout)
        name.set_edit_text(payload.source_pdf)
        self._child(dialog, self.selectors.file_open_button).click_input()
        viewer = self._desktop().window(title=self.selectors.document_viewer)
        viewer.wait("exists ready", timeout=self.timeout)
        self._child(viewer, self.selectors.document_close).click_input()

    def save(self) -> str:
        self._require_verified()
        self._control(self.selectors.save).click_input()
        deadline = time.time() + self.timeout
        voucher = ""
        while time.time() < deadline:
            try:
                voucher = self._control(self.selectors.voucher_no).window_text().strip()
            except Exception as exc:
                raise ErpSaveUncertain(f"保存后无法读取凭证号：{exc}") from exc
            if voucher:
                return voucher
            time.sleep(0.2)
        if not voucher:
            raise ErpSaveUncertain(
                f"点击保存后 {self.timeout:.0f} 秒内没有返回凭证号，也没有自动关闭窗口；禁止自动重试"
            )
        return voucher

    def close(self, *, save: bool) -> None:
        self._require_verified()
        self._control(self.selectors.close).click_input()

    def rollback_test_invoice(self, voucher_no: str) -> None:
        if not self.test_company:
            raise PermissionError("只能在测试公司执行回滚")
        self._require_verified()
        raise ErpNotVerified("ERP 回滚流程尚未完成 UI 勘察")

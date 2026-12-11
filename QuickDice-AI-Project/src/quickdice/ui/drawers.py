"""右侧抽屉：不新增页面，把「编码规则 / 单票核对 / 批次历史」挂在当前页上。"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QWidget,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QHeaderView)

from .components import SecondaryButton, PrimaryButton
from .tokens import TOKENS as T
from ..paths import OUTPUT_DIR


class Drawer(QDialog):
    """统一抽屉外壳：标题栏 + 关闭 + 内容区，固定宽度贴右侧。"""

    WIDTH = 980

    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
        self.setModal(False)
        self.setObjectName("drawer")
        self.setStyleSheet(f"#drawer {{ background: {T.surface}; border: 1px solid {T.border};"
                           f" border-left: 2px solid {T.primary}; border-radius: {T.radius_large}px; }}")
        self.setFixedWidth(self.WIDTH)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 12, 14, 12)
        outer.setSpacing(8)
        head = QHBoxLayout()
        self.title_label = QLabel(title)
        self.title_label.setStyleSheet("font-size:15px;font-weight:700;color:#1A365D;")
        head.addWidget(self.title_label)
        head.addStretch()
        self.head_row = head
        self.close_btn = SecondaryButton("× 关闭")
        self.close_btn.clicked.connect(self.hide)
        head.addWidget(self.close_btn)
        outer.addLayout(head)
        self.body = QVBoxLayout()
        self.body.setSpacing(8)
        outer.addLayout(self.body, 1)
        self._parent_widget = parent

    def show_at(self, anchor: QWidget | None = None) -> None:
        """贴主窗口右侧显示。"""
        host = (anchor or self._parent_widget)
        if host is not None:
            geo = host.window().frameGeometry()
            width = min(self.WIDTH, max(720, geo.width() - 120))
            self.setFixedWidth(width)
            self.resize(width, max(520, geo.height() - 110))
            self.move(geo.right() - width - 20, geo.top() + 70)
        self.show()
        self.raise_()
        self.activateWindow()

    def _check(self, title: str, ok: bool, detail: str, *, warn_if_unknown: bool = False,
               warn_only: bool = False) -> None:
        """一条校验结论：通过=绿点，警告=黄点，失败=红点。"""
        tone = "success" if ok else ("warning" if (warn_only or warn_if_unknown) else "error")
        color = {"success": T.success, "warning": T.warning, "error": T.error}[tone]
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 6)
        layout.setSpacing(2)
        head = QLabel(f"● {title}" + ("" if ok else " · 需人工确认"))
        head.setStyleSheet(f"color:{color};font-weight:600;")
        layout.addWidget(head)
        body = QLabel(detail)
        body.setWordWrap(True)
        body.setStyleSheet(f"color:{T.secondary};")
        layout.addWidget(body)
        self.body.addWidget(box)

    def add_header_action(self, button) -> None:
        """把按钮放到标题栏，位于「关闭」左侧。"""
        index = self.head_row.indexOf(self.close_btn)
        self.head_row.insertWidget(max(0, index), button)

    def set_title(self, text: str) -> None:
        self.title_label.setText(text)

    def clear_body(self) -> None:
        while self.body.count():
            item = self.body.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()


class StockDrawer(Drawer):
    """发票编码规则（原「规则模板 → 发票编码」子页）。"""

    def __init__(self, window):
        super().__init__("发票编码规则", window)
        self.window = window
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        inner = QWidget()
        self.inner_layout = QVBoxLayout(inner)
        self.inner_layout.setContentsMargins(0, 0, 4, 0)
        self.inner_layout.setSpacing(8)
        scroll.setWidget(inner)
        self.body.addWidget(scroll, 1)
        window._stock(self.inner_layout)

    def showEvent(self, event):
        super().showEvent(event)
        summary = getattr(self.window, "stock_summary", None)
        if summary is not None:
            self.set_title(f"发票编码规则 · {summary.text()}")


class ReceiptDrawer(Drawer):
    """单票核对：金额勾稽 / VAT 匹配 / Code 来源 / 17 列预览，全部读真实数据。"""

    def __init__(self, window):
        super().__init__("单票核对", window)
        self.window = window

    def show_ticket(self, key: str, entry: dict, preflight: dict | None) -> None:
        from decimal import Decimal, ROUND_HALF_UP
        self.clear_body()
        self.set_title(f"单票核对 · {key}")
        lines = entry.get("lines") or []
        # 新流程没有 PREFLIGHT-*.json（preflight 恒为空），票面金额改为优先取录入数据本身
        pre = preflight or {}
        total = entry.get("invoice_total") if entry.get("invoice_total") is not None else pre.get("invoice_total")
        amount = entry.get("amount_before_tax") if entry.get("amount_before_tax") is not None else pre.get("amount_before_tax")
        vat = entry.get("vat_amount") if entry.get("vat_amount") is not None else pre.get("vat_amount")

        def money(value) -> Decimal:
            try:
                return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            except Exception:
                return Decimal("0.00")

        detail = QLabel(f"{entry.get('supplier_name','')} · {entry.get('invoice_date','')}")
        detail.setStyleSheet(f"color:{T.secondary};")
        self.body.addWidget(detail)
        # 预检问题 + 人工处理（用户 2026-11-23：报了「需人工确认」却没有让人确认 / 纠正的地方）
        self.body.addWidget(self._issue_panel(key, entry))

        # ① 金额勾稽
        line_sum = sum((money(l.get("quantity")) * money(l.get("unit_price")) for l in lines),
                       Decimal("0.00")).quantize(Decimal("0.01"))
        ok_math = total is not None and money(total) == (line_sum + money(vat))
        self._check("金额勾稽", ok_math,
                    f"{len(lines)} 行明细 {line_sum} + VAT {vat or '-'} = {line_sum + money(vat)}"
                    f"，票面含税 {total or '未读到'}",
                    warn_if_unknown=total is None)
        # 税前金额：原来取了 amount_before_tax 却没参与核对（A11）
        ok_net = amount is not None and money(amount) == line_sum
        self._check("税前金额", ok_net,
                    f"明细合计 {line_sum}，票面税前 {amount if amount is not None else '未读到'}",
                    warn_if_unknown=amount is None)

        # 税务二维码（R-50：只核对，不改值）
        qr = entry.get("qr_check") or {}
        if qr.get("status") == "ok":
            diff = qr.get("mismatches") or []
            self._check("二维码核对", not diff,
                        "；".join(f"{d.get('label')}：二维码 {d.get('qr')}，识别 {d.get('recognized')}" for d in diff)
                        or "供应商 VAT、总额、税额、日期与二维码一致", warn_only=True)
        elif qr:
            self._check("二维码核对", False, "没读到税务二维码，无法交叉核对", warn_only=True)

        # ② VAT / 供应商匹配（类型在生成表格时已判定）
        account = entry.get("supplier_account") or ""
        candidates = entry.get("supplier_candidates") or []
        status = entry.get("supplier_status") or ("existing" if account else "new")
        kind = {
            "existing": "老供应商", "duplicate": "ERP 重复建档",
            "candidate": "名称近似，VAT 未对上", "new": "新供应商", "manual": "手工指定",
        }.get(status, "未判定")
        if account and not candidates:
            self._check("供应商匹配", True, f"{kind}：VAT {entry.get('supplier_vat','')} → {account}（唯一命中）")
        elif candidates:
            self._check("供应商匹配", False, f"{kind}：VAT 命中多条（{', '.join(candidates)}），取字段最全的一条", warn_only=True)
        else:
            self._check("供应商匹配", False, f"{kind}：VAT {entry.get('supplier_vat','')} 未命中台账，将按票面建档", warn_only=True)

        # 阿语字段：生成阶段已尽量补全，仍缺的在这里提示
        missing = entry.get("arabic_missing") or []
        if missing:
            self._check("阿语字段", False,
                        f"{len(missing)} 项未生成（{'、'.join(m[:14] for m in missing[:3])}），录入将留空",
                        warn_only=True)

        # ③ Code 来源
        generated = [l.get("code", "") for l in lines if not (l.get("code") or "").strip()]
        if generated:
            self._check("Code 来源", False, f"{len(generated)} 行无票面 Code，需按 Stock Group 生成", warn_only=True)
        else:
            self._check("Code 来源", True, "全部来自票面 Code")

        # 17 列预览
        self.body.addWidget(QLabel("17 列预览"))
        table = QTableWidget(len(lines), 5)
        table.setHorizontalHeaderLabels(["SlNo", "Code", "Description", "Qty", "Price"])
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.horizontalHeader().setStretchLastSection(False)
        table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        # 2026-11-21 用户反馈：Code/Description 被省略号截断，看不到完整内容。
        # 列宽给足 + 自动换行 + tooltip，三种方式都能看到全文。
        table.setWordWrap(True)
        table.setColumnWidth(0, 46)
        table.setColumnWidth(1, 132)
        table.setColumnWidth(3, 64)
        table.setColumnWidth(4, 74)
        for row, line in enumerate(lines):
            values = [str(row + 1), line.get("code", ""), line.get("description", ""),
                      str(line.get("quantity", "")), str(line.get("unit_price", ""))]
            for col, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                item.setToolTip(str(value))
                table.setItem(row, col, item)
        table.resizeRowsToContents()
        table.setMinimumHeight(150)
        self.body.addWidget(table, 1)
        self.show_at(self.window)

    # ---------- 预检问题的人工处理 ----------
    def _page(self):
        return getattr(self.window, "erp_entry", None)

    def _issue_panel(self, key: str, entry: dict) -> QWidget:
        from PySide6.QtWidgets import QFormLayout, QLineEdit
        from ..erp.manual_review import EDITABLE
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 4)
        layout.setSpacing(6)
        details = entry.get("issue_details") or []
        pending = [d for d in details if d.get("level") in ("warn", "error")]
        blocking = [d for d in pending if d.get("level") == "error"]
        handled = [d for d in details if d.get("confirmed") or d.get("code") == "manual_corrected"]
        if pending:
            head = QLabel(f"预检问题：{len(pending)} 条需要处理" + (f"（其中 {len(blocking)} 条会阻止自动录入）" if blocking else ""))
            head.setStyleSheet(f"color:{T.error if blocking else T.warning};font-weight:600;")
        else:
            head = QLabel("预检：没有需要处理的问题" + ("（已人工处理）" if handled else ""))
            head.setStyleSheet(f"color:{T.success};font-weight:600;")
        layout.addWidget(head)
        for item in pending + handled:
            color = {"error": T.error, "warn": T.warning}.get(item.get("level"), T.secondary)
            label = QLabel(f"· {item.get('text', '')}")
            label.setWordWrap(True)
            label.setStyleSheet(f"color:{color};")
            layout.addWidget(label)
        guide = QLabel("怎么处理：先点「打开发票」对照票面。\n"
                       "· 票面和识别结果一致（问题是误报或票面本身如此）→ 点「确认无误，照常录入」，这张会自动勾选、照常录。\n"
                       "· 某个字段读错了 → 点「修改票面信息」，改成票面上的值后保存，会重新生成这张票的数据。\n"
                       "· 整张读得很乱（明细、金额都不对）→ 点「单独重新识别」，只重识别这一张。\n"
                       "· 文件名的票号写错 → 在文件夹里把文件名改成票面票号，再点「刷新清单」。")
        guide.setWordWrap(True)
        guide.setStyleSheet(f"color:{T.secondary};")
        layout.addWidget(guide)

        row = QHBoxLayout()
        open_btn = SecondaryButton("打开发票")
        open_btn.clicked.connect(lambda: self._open_pdf(entry))
        row.addWidget(open_btn)
        confirm_btn = PrimaryButton("确认无误，照常录入")
        confirm_btn.setEnabled(bool(pending))
        confirm_btn.clicked.connect(lambda: self._confirm(key, entry, pending))
        row.addWidget(confirm_btn)
        edit_btn = SecondaryButton("修改票面信息")
        row.addWidget(edit_btn)
        again_btn = SecondaryButton("单独重新识别")
        again_btn.clicked.connect(lambda: self._recognize_again(key, entry))
        row.addWidget(again_btn)
        row.addStretch()
        layout.addLayout(row)

        form_box = QWidget()
        form = QFormLayout(form_box)
        form.setContentsMargins(0, 4, 0, 0)
        self._edits = {}
        for field, label in EDITABLE.items():
            edit = QLineEdit(str(entry.get(field) if entry.get(field) is not None else ""))
            edit.setPlaceholderText("按票面填写")
            self._edits[field] = edit
            form.addRow(label, edit)
        save_btn = PrimaryButton("保存更正并重新生成")
        save_btn.clicked.connect(lambda: self._save_corrections(key, entry))
        form.addRow("", save_btn)
        form_box.setVisible(False)
        edit_btn.clicked.connect(lambda: form_box.setVisible(not form_box.isVisible()))
        layout.addWidget(form_box)
        return box

    def _open_pdf(self, entry: dict) -> None:
        import os
        path = str(entry.get("source_pdf") or "")
        try:
            os.startfile(path)                      # 用系统默认的 PDF 阅读器打开
        except Exception as exc:
            self._notify(f"打不开发票：{exc}", "error")

    def _notify(self, text: str, tone: str = "success") -> None:
        page = self._page()
        if page is not None:
            try:
                page._log(("[info] " if tone == "success" else "[warn] ") + text)
                page.status.set_status(text, tone)
            except Exception:
                pass

    def _sha(self, entry: dict) -> str:
        sha = str(entry.get("source_sha") or "")
        if not sha and entry.get("source_pdf"):
            try:
                from ..recognition_ledger import _file_sha
                from pathlib import Path
                sha = _file_sha(Path(str(entry["source_pdf"])))
            except OSError:
                sha = ""
        return sha

    def _confirm(self, key: str, entry: dict, pending: list[dict]) -> None:
        from ..erp import manual_review
        try:
            manual_review.confirm(self._sha(entry), key, [d.get("code") for d in pending],
                                  [d.get("text") for d in pending])
        except Exception as exc:
            self._notify(f"{key} 确认失败：{exc}", "error")
            return
        self._notify(f"{key} 已人工确认无误，重新生成后将照常录入")
        self._after_change()

    def _save_corrections(self, key: str, entry: dict) -> None:
        from ..erp import manual_review
        fields = {}
        for field, edit in self._edits.items():
            text = edit.text().strip()
            original = str(entry.get(field) if entry.get(field) is not None else "").strip()
            if text != original:
                fields[field] = text
        if not fields:
            self._notify(f"{key} 没有改动", "warning")
            return
        try:
            manual_review.correct(self._sha(entry), key, fields)
        except Exception as exc:
            self._notify(f"{key} 保存更正失败：{exc}", "error")
            return
        names = "、".join(manual_review.EDITABLE[f] for f in fields)
        self._notify(f"{key} 已保存人工更正（{names}），正在重新生成")
        self._after_change()

    def _recognize_again(self, key: str, entry: dict) -> None:
        page = self._page()
        sha = self._sha(entry)
        if page is None or not sha:
            self._notify(f"{key} 无法单独重新识别（找不到发票文件）", "error")
            return
        from ..erp import manual_review
        manual_review.clear(sha)                    # 重新识别 = 从头来，旧的确认 / 更正不再适用
        self.hide()
        page.reidentify_one(sha, key)

    def _after_change(self) -> None:
        page = self._page()
        self.hide()
        if page is not None:
            try:
                page.rebuild()
            except Exception as exc:
                self._notify(f"重新生成失败：{exc}", "error")


class BatchDrawer(Drawer):
    """批次历史 + 导出对账单。"""

    def __init__(self, window):
        super().__init__("批次历史", window)
        self.window = window

    def load(self) -> None:
        import json
        from pathlib import Path as _P
        self.clear_body()
        # N21（2026-11-22）：原来只读 BATCH-RUN.json（每批整体覆盖），「批次历史」实际只有最后一批。
        # 现在读 output/batches/ 下每批的归档，新的在前；老的 BATCH-RUN.json 没有归档时也读进来。
        runs = []
        archive_dir = _P(OUTPUT_DIR) / "batches"
        files = sorted(archive_dir.glob("BATCH-RUN-*.json"), key=lambda p: p.stat().st_mtime, reverse=True) \
            if archive_dir.is_dir() else []
        legacy = _P(OUTPUT_DIR) / "BATCH-RUN.json"
        seen_ids = set()
        for path in files + ([legacy] if legacy.is_file() else []):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            run_id = data.get("run_id") or ""
            if run_id and run_id in seen_ids:
                continue                                   # BATCH-RUN.json 就是最新一批的副本
            seen_ids.add(run_id)
            from datetime import datetime as _dt
            runs.append({"label": run_id or _dt.fromtimestamp(path.stat().st_mtime).strftime("%Y%m%d-%H%M%S"),
                         "results": data.get("results") or [], "summary": data.get("summary") or {}})
        vouchers = self._vouchers()
        if vouchers:
            self.body.addWidget(QLabel(f"ERP 凭证记录：{len(vouchers)} 条"))
        if not runs:
            hint = QLabel("还没有批次记录。跑一次录入后再来看。")
            hint.setStyleSheet(f"color:{T.secondary};")
            self.body.addWidget(hint)
            self.show_at(self.window)
            return
        rows = [(run["label"], item) for run in runs[:20] for item in run["results"]]
        total_ok = sum(1 for _label, item in rows if item.get("ok"))
        self.body.addWidget(QLabel(f"共 {len(runs)} 批（显示最近 {min(len(runs), 20)} 批）· {len(rows)} 票 · 成功 {total_ok}"))
        table = QTableWidget(len(rows), 5)
        table.setHorizontalHeaderLabels(["批次", "发票号", "凭证号", "耗时(s)", "结果"])
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        header = table.horizontalHeader()
        for column in range(5):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        for row, (label, item) in enumerate(rows):
            cells = [label, item.get("invoice", ""), item.get("voucher_no", ""),
                     f"{item.get('seconds', 0):.0f}", "成功" if item.get("ok") else (item.get("error") or "失败")]
            for col, value in enumerate(cells):
                table.setItem(row, col, QTableWidgetItem(str(value)))
        table.setMinimumHeight(180)
        self.body.addWidget(table, 1)
        if not getattr(self, "_export_added", False):
            # 每次打开都 add_header_action 会叠出多个「导出」按钮；只加一次，点击时取当前显示的记录
            export = PrimaryButton("导出对账单 CSV")
            export.clicked.connect(lambda: self._export([item for _label, item in getattr(self, "_rows", [])]))
            self.add_header_action(export)
            self._export_added = True
        self._rows = rows
        self.show_at(self.window)

    def _vouchers(self) -> list[dict]:
        import sqlite3
        try:
            con = sqlite3.connect(f"file:{self.window.store.path}?mode=ro", uri=True)
            con.row_factory = sqlite3.Row
            try:
                rows = con.execute(
                    "select voucher_no, invoice_key, status from erp_vouchers").fetchall()
            finally:
                con.close()
            return [dict(r) for r in rows]
        except Exception:
            return []

    def _export(self, results: list[dict]) -> None:
        import csv
        import json
        from datetime import datetime as _dt
        from pathlib import Path as _P
        from ..erp import entrydata
        target_dir = _P(OUTPUT_DIR) / "reports"
        target_dir.mkdir(parents=True, exist_ok=True)
        path = target_dir / f"对账单-{_dt.now():%Y%m%d-%H%M}.csv"
        # 改造前的批次记录没有金额/供应商，回填一次，别让对账单缺列
        try:
            entries = json.loads((_P(OUTPUT_DIR) / "ERP-ENTRY-DATA.json").read_text(encoding="utf-8"))
        except Exception:
            entries = {}
        labels = {"existing": "老", "duplicate": "重", "candidate": "近", "new": "新", "manual": "手"}
        with path.open("w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.writer(stream)
            writer.writerow(["发票号", "凭证号", "耗时(秒)", "结果", "失败原因",
                             "供应商", "供应商类型", "含税金额", "币种"])
            for item in results:
                entry = entries.get(item.get("invoice")) or {}
                status = item.get("supplier_status") or entry.get("supplier_status") or ""
                total = item.get("total") or ""
                currency = item.get("currency") or ""
                if not total:
                    # 新流程没有预检文件：先取录入数据里的票面总额，再退回老预检
                    payload = entrydata.preflight_for(item.get("invoice", "")) or {}
                    total = str(entry.get("invoice_total") or payload.get("invoice_total") or "")
                    currency = currency or str(payload.get("currency") or "")
                writer.writerow([
                    item.get("invoice", ""), item.get("voucher_no", ""),
                    f"{item.get('seconds', 0):.1f}",
                    "成功" if item.get("ok") else "失败", item.get("error", ""),
                    item.get("supplier") or entry.get("supplier_name") or "",
                    labels.get(status, status), total, currency,
                ])
        if hasattr(self.window, "toast"):
            self.window.toast.notify(f"对账单已导出：{path.name}")


class PlatformDrawer(Drawer):
    """平台识别设置抽屉：API Key、服务地址、验证与应用、输出上限（半宽 490px）。"""

    WIDTH = 490

    def __init__(self, window, panel):
        super().__init__("平台配置", window)
        self.window = window
        self.panel = panel
        self.panel.setParent(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setWidget(self.panel)
        self.body.addWidget(scroll, 1)

    def show_at(self, anchor: QWidget | None = None) -> None:
        host = (anchor or self._parent_widget)
        if host is not None:
            geo = host.window().frameGeometry()
            width = min(self.WIDTH, max(400, geo.width() - 120))
            self.setFixedWidth(width)
            self.resize(width, max(500, geo.height() - 110))
            self.move(geo.right() - width - 20, geo.top() + 70)
        self.show()
        self.raise_()
        self.activateWindow()

    def open_for(self, name: str) -> None:
        self.set_title(f"平台配置 · {name}")
        self.show_at(self.window)

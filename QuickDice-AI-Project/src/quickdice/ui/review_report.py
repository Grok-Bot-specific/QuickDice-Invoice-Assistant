"""录票结束后的「需人工核实的发票」表格（用户 2026-11-23 要求）。

用户原话：完成录票后要给用户一个表格，列出所有需要人工核实的发票，并说明需要核实的部分；
表格里不要出现内容省略或被遮挡，行列高宽要自适应。

来源：本批跑批结果（失败 / 跳过 / 录入带警告）+ 当前待录清单里没录、有阻断问题的票 + 页数过多被跳过的长票。
collect_review_rows 是纯函数（离线可测），ReviewDialog 只负责显示。
"""
from __future__ import annotations

import re
from pathlib import Path

ADVICE_ISSUES = "双击这张票打开「单票核对」：对照票面后选「确认无误，照常录入」/「修改票面信息」/「单独重新识别」，再录"
ADVICE_FAILED = "到 ERP 查这张有没有留下空凭证（点过上传就会占用凭证号）；处理后重新录"
ADVICE_DUP = "到 ERP 核对是否已录过；确认重复就把文件移出当前路径，或改成已录文件名"
ADVICE_WARN = "到 ERP 打开该凭证，按左边说明核对"
ADVICE_LONG = "页数 ≥20，自动流程跳过：在 ERP 里手工录入，或拆成小文件后再识别"
ADVICE_NAME = "文件名的票号与票面不一致：在文件夹里把文件名改成票面票号，再点「刷新清单」"


def _issues(entry: dict, levels=("error", "warn")) -> list[str]:
    return [str(d.get("text") or "") for d in (entry or {}).get("issue_details") or []
            if d.get("level") in levels and d.get("text")]


def _file(entry: dict) -> str:
    return Path(str((entry or {}).get("source_pdf") or "")).name


def collect_review_rows(results: list[dict], rows: dict, long_list: list[dict] | None = None,
                        invoice_root: str | None = None) -> list[dict]:
    """返回 [{invoice, file, status, detail, advice}]，按「失败 → 未录 → 已录需核对 → 长票」排序。"""
    out: list[dict] = []
    done = set()
    for result in results or []:
        key = str(result.get("invoice") or "")
        entry = (rows or {}).get(key) or {}
        done.add(key)
        error = str(result.get("error") or "")
        warnings = [str(w) for w in result.get("warnings") or [] if w]
        voucher = str(result.get("voucher_no") or "")
        if result.get("skipped") and error.startswith("DUPLICATE"):
            out.append(dict(invoice=key, file=_file(entry), status="未录：疑似重复",
                            detail="\n".join(warnings) or error, advice=ADVICE_DUP, order=1))
        elif result.get("skipped"):
            detail = _issues(entry) or warnings or [error]
            name_issue = any("文件名" in d for d in detail)
            out.append(dict(invoice=key, file=_file(entry), status="未录：预检有问题",
                            detail="\n".join(detail), advice=ADVICE_NAME if name_issue else ADVICE_ISSUES, order=1))
        elif not result.get("ok"):
            detail = [f"失败原因：{error}" if error else "失败原因未记录"]
            if voucher:
                detail.append(f"可能已占用凭证号 {voucher}")
            out.append(dict(invoice=key, file=_file(entry), status="录入失败",
                            detail="\n".join(detail), advice=ADVICE_FAILED, order=0))
        else:
            notes = warnings + [t for t in _issues(entry, ("warn",)) if t not in warnings]
            if notes:
                out.append(dict(invoice=key, file=_file(entry), status=f"已录 {voucher}，需核对",
                                detail="\n".join(notes), advice=ADVICE_WARN, order=2))
    for key, entry in (rows or {}).items():
        if key in done:
            continue
        errors = _issues(entry, ("error",))
        if errors:
            name_issue = any("文件名" in e for e in errors)
            out.append(dict(invoice=key, file=_file(entry), status="未录：有阻断问题（未勾选）",
                            detail="\n".join(errors), advice=ADVICE_NAME if name_issue else ADVICE_ISSUES, order=1))
    root = str(invoice_root or "").replace("/", "\\").rstrip("\\").lower()
    seen_long = set()
    for item in long_list or []:
        path = str(item.get("path") or "")
        if root and not path.replace("/", "\\").lower().startswith(root):
            continue                                   # 不在当前发票路径里的旧记录不报
        if path in seen_long or (path and not Path(path).exists()):
            continue
        seen_long.add(path)
        name = Path(path).name
        number = re.split(r"\s+", Path(path).stem)[0] if path else ""
        out.append(dict(invoice=number, file=name, status="未录：页数过多",
                        detail=f"{item.get('pages')} 页（≥20 页的票自动流程不处理）", advice=ADVICE_LONG, order=3))
    out.sort(key=lambda r: r["order"])
    for row in out:
        row.pop("order", None)
    return out


COLUMNS = [("invoice", "发票号"), ("file", "文件名"), ("status", "结果"), ("detail", "需要核实的内容"), ("advice", "怎么处理")]


def as_tsv(rows: list[dict]) -> str:
    lines = ["\t".join(title for _k, title in COLUMNS)]
    for row in rows:
        lines.append("\t".join(str(row.get(k) or "").replace("\n", "；").replace("\t", " ") for k, _t in COLUMNS))
    return "\n".join(lines)


def show_review_dialog(parent, rows: list[dict], title_suffix: str = ""):
    """显示表格；没有需要核实的票返回 None。调用方要保住返回的对象引用（非模态）。"""
    if not rows:
        return None
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtWidgets import (QDialog, QHBoxLayout, QHeaderView, QLabel, QTableWidget,
                                   QTableWidgetItem, QVBoxLayout)
    from .components import PrimaryButton, SecondaryButton

    class ReviewDialog(QDialog):
        def __init__(self):
            super().__init__(parent)
            self.setWindowTitle(f"录入完成：需要人工核实的发票（{len(rows)} 张）{title_suffix}")
            self.setModal(False)
            layout = QVBoxLayout(self)
            tip = QLabel(f"下面 {len(rows)} 张需要你核实。每行写了要核实的内容和处理办法；"
                         "表格可拖动窗口大小，文字会自动换行，不会被省略。")
            tip.setWordWrap(True)
            layout.addWidget(tip)
            table = QTableWidget(len(rows), len(COLUMNS))
            table.setHorizontalHeaderLabels([t for _k, t in COLUMNS])
            table.verticalHeader().setVisible(False)
            table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
            table.setWordWrap(True)
            table.setTextElideMode(Qt.TextElideMode.ElideNone)      # 不出现「…」省略
            table.setVerticalScrollMode(QTableWidget.ScrollMode.ScrollPerPixel)
            for r, row in enumerate(rows):
                for c, (key, _title) in enumerate(COLUMNS):
                    item = QTableWidgetItem(str(row.get(key) or ""))
                    item.setToolTip(str(row.get(key) or ""))
                    item.setTextAlignment(int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop))
                    table.setItem(r, c, item)
            header = table.horizontalHeader()
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
            header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
            header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
            header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
            header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
            # 行高跟着内容走：列宽变化（拖窗口）后自动重算，长说明永远完整显示
            table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
            self.table = table
            layout.addWidget(table, 1)
            buttons = QHBoxLayout()
            copy_btn = SecondaryButton("复制表格")
            copy_btn.clicked.connect(lambda: QGuiApplication.clipboard().setText(as_tsv(rows)))
            buttons.addWidget(copy_btn)
            buttons.addStretch()
            close_btn = PrimaryButton("我知道了")
            close_btn.clicked.connect(self.close)
            buttons.addWidget(close_btn)
            layout.addLayout(buttons)
            # 窗口按内容定大小：宽取屏幕 85%，高按行数估算、不超过屏幕 85%
            screen = QGuiApplication.primaryScreen().availableGeometry()
            width = int(screen.width() * 0.85)
            lines = sum(max(1, str(row.get("detail") or "").count("\n") + 1,
                            len(str(row.get("advice") or "")) // 40 + 1) for row in rows)
            height = min(int(screen.height() * 0.85), 160 + lines * 26)
            self.resize(width, max(360, height))

    dialog = ReviewDialog()
    dialog.show()
    dialog.table.resizeRowsToContents()
    return dialog

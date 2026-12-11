"""纯 Python DOCX 核对/纠错报告生成器（零第三方依赖，兼容任意盘符与 exFAT）。

输出符合 OOXML 标准的 .docx 文档，包含：
1. 报告总览（核对时间、模式、总票数、通过/已纠错/有差异/失败统计）
2. 全批汇总表
3. 逐票 13 项核对与纠错明细表
"""
from __future__ import annotations

from datetime import datetime
import io
from pathlib import Path
from xml.sax.saxutils import escape
import zipfile

from .models import CheckStatus, InspectResult
from .paths import atomic_write_bytes

CONTENT_TYPES_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>"""

RELS_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""

DOC_RELS_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"/>"""

STATUS_COLORS = {
    CheckStatus.MATCH.value: "1E7E34",
    CheckStatus.FIXED.value: "0D6EFD",
    CheckStatus.MISMATCH.value: "C82333",
    CheckStatus.MISSING.value: "C82333",
    CheckStatus.NEEDS_MANUAL.value: "B85C00",
    CheckStatus.LOCKED.value: "6F42C1",
    CheckStatus.SKIPPED.value: "6C757D",
}


def _p(text: str, bold: bool = False, size_half_pt: int = 20, color: str = "222222", space_after: int = 100) -> str:
    b_xml = "<w:b/>" if bold else ""
    return (
        f'<w:p><w:pPr><w:spacing w:after="{space_after}"/></w:pPr>'
        f'<w:r><w:rPr><w:rFonts w:ascii="Microsoft YaHei" w:eastAsia="Microsoft YaHei" w:hAnsi="Microsoft YaHei"/>'
        f'{b_xml}<w:color w:val="{color}"/><w:sz w:val="{size_half_pt}"/></w:rPr>'
        f'<w:t xml:space="preserve">{escape(str(text or ""))}</w:t></w:r></w:p>'
    )


def _cell(text: str, bold: bool = False, fill: str = "", color: str = "222222", width_dxa: int = 1800) -> str:
    shd = f'<w:shd w:val="clear" w:color="auto" w:fill="{fill}"/>' if fill else ""
    return (
        f'<w:tc><w:tcPr><w:tcW w:w="{width_dxa}" w:type="dxa"/>{shd}'
        f'<w:tcMar><w:top w:w="70" w:type="dxa"/><w:bottom w:w="70" w:type="dxa"/>'
        f'<w:left w:w="100" w:type="dxa"/><w:right w:w="100" w:type="dxa"/></w:tcMar></w:tcPr>'
        f'{_p(text, bold=bold, size_half_pt=18, color=color, space_after=0)}</w:tc>'
    )


def _table(headers: list[str], rows: list[list[tuple[str, str]]], widths: list[int]) -> str:
    borders = (
        '<w:tblBorders>'
        '<w:top w:val="single" w:sz="4" w:space="0" w:color="CCCCCC"/>'
        '<w:left w:val="single" w:sz="4" w:space="0" w:color="CCCCCC"/>'
        '<w:bottom w:val="single" w:sz="4" w:space="0" w:color="CCCCCC"/>'
        '<w:right w:val="single" w:sz="4" w:space="0" w:color="CCCCCC"/>'
        '<w:insideH w:val="single" w:sz="4" w:space="0" w:color="E0E0E0"/>'
        '<w:insideV w:val="single" w:sz="4" w:space="0" w:color="E0E0E0"/>'
        '</w:tblBorders>'
    )
    tr_head = "<w:tr>" + "".join(
        _cell(h, bold=True, fill="E9EFF7", color="1A365D", width_dxa=w)
        for h, w in zip(headers, widths)
    ) + "</w:tr>"
    body_rows = []
    for row in rows:
        tds = "".join(
            _cell(text, bold=(color != "222222"), color=color, width_dxa=w)
            for (text, color), w in zip(row, widths)
        )
        body_rows.append(f"<w:tr>{tds}</w:tr>")
    return f'<w:tbl><w:tblPr>{borders}</w:tblPr>{tr_head}{"".join(body_rows)}</w:tbl>'


def generate_docx_report(
    results: list[InspectResult],
    output_path: Path | str,
    title: str = "QuickDice ERP 发票核对与纠错报告",
    mode_label: str = "",
) -> Path:
    """生成 DOCX 核对报告并原子写入到用户指定的 output_path。"""
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    total = len(results)
    passed = sum(1 for r in results if r.overall_status == "通过")
    fixed = sum(1 for r in results if r.overall_status == "已自动纠错")
    diff = sum(1 for r in results if r.overall_status in ("存在差异", "需人工处理"))
    failed = sum(1 for r in results if r.overall_status == "失败")

    parts: list[str] = [
        _p(title, bold=True, size_half_pt=32, color="1A365D", space_after=140),
        _p(f"生成时间：{now_str}    运行模式：{mode_label or '默认'}", size_half_pt=20, color="555555", space_after=120),
        _p(f"本次共核对 {total} 张发票：通过 {passed} 张 ｜ 已自动纠错 {fixed} 张 ｜ 存在差异/需人工 {diff} 张 ｜ 失败 {failed} 张",
           bold=True, size_half_pt=22, color="1A365D", space_after=180),
        _p("一、汇总清单", bold=True, size_half_pt=26, color="1A365D", space_after=100),
    ]

    summary_rows: list[list[tuple[str, str]]] = []
    for idx, r in enumerate(results, start=1):
        status_color = "1E7E34" if r.overall_status == "通过" else ("0D6EFD" if r.overall_status == "已自动纠错" else "C82333")
        note = r.error or ("；".join(r.actions_taken) if r.actions_taken else "-")
        summary_rows.append([
            (str(idx), "222222"),
            (r.voucher_no or "-", "222222"),
            (r.invoice_no or "-", "222222"),
            (r.overall_status, status_color),
            (str(r.mismatch_count()), "C82333" if r.mismatch_count() else "222222"),
            (str(r.fixed_count()), "0D6EFD" if r.fixed_count() else "222222"),
            (note[:120], "555555"),
        ])

    parts.append(
        _table(
            ["#", "ERP 凭证号", "发票号", "总状态", "差异项", "已修正", "说明/动作"],
            summary_rows,
            [500, 1700, 1500, 1200, 750, 750, 2900],
        )
    )

    parts.append(_p("", space_after=140))
    parts.append(_p("二、逐票核对明细", bold=True, size_half_pt=26, color="1A365D", space_after=100))

    for idx, r in enumerate(results, start=1):
        parts.append(
            _p(
                f"{idx}. 凭证号：{r.voucher_no or '未解析'}  ｜  发票号：{r.invoice_no or '-'}  ｜  结果：{r.overall_status}",
                bold=True,
                size_half_pt=22,
                color="1A365D",
                space_after=80,
            )
        )
        parts.append(_p(f"原文件：{r.pdf_path}", size_half_pt=18, color="666666", space_after=80))
        if r.error:
            parts.append(_p(f"异常说明：{r.error}", bold=True, size_half_pt=18, color="C82333", space_after=80))
        if r.checks:
            detail_rows: list[list[tuple[str, str]]] = []
            for c in r.checks:
                st = c.status.value
                col = STATUS_COLORS.get(st, "222222")
                detail_rows.append([
                    (c.label, "222222"),
                    (c.expected or "-", "222222"),
                    (c.actual or "-", "222222"),
                    (st, col),
                    (c.detail or c.fixed_value or "-", "555555"),
                ])
            parts.append(
                _table(
                    ["核对项", "原发票标准值", "ERP 实际值", "状态", "说明 / 修正"],
                    detail_rows,
                    [1900, 2100, 2100, 1100, 2100],
                )
            )
        parts.append(_p("", space_after=120))

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:body>'
        + "".join(parts)
        + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="1000" w:right="900" w:bottom="1000" w:left="900"/></w:sectPr>'
        '</w:body></w:document>'
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", CONTENT_TYPES_XML)
        zf.writestr("_rels/.rels", RELS_XML)
        zf.writestr("word/_rels/document.xml.rels", DOC_RELS_XML)
        zf.writestr("word/document.xml", document_xml.encode("utf-8"))

    target = Path(output_path)
    if target.suffix.lower() != ".docx":
        target = target.with_suffix(".docx")
    if not atomic_write_bytes(target, buf.getvalue()):
        raise OSError(f"无法写入 DOCX 报告：{target}")
    return target


def _build_mode1_brief_note(r: InspectResult) -> tuple[str, str]:
    """为模式 1 生成极简说明：明确三金额是否有问题 + 哪里检查出问题。返回 (说明文本, 颜色hex)。"""
    if r.error:
        return f"核对失败：{r.error}", "C82333"

    # 1. 明确三个金额（税前 Amount / VAT / 含税 Total）是否有问题
    amt_check = next((c for c in r.checks if c.key == "vat_and_total"), None)
    if amt_check is None:
        amt_note = "三金额未读取"
        amt_bad = True
    elif amt_check.status in (CheckStatus.MATCH, CheckStatus.FIXED):
        amt_note = "三金额正常"
        amt_bad = False
    else:
        detail = (amt_check.detail or f"原票:{amt_check.expected} vs ERP:{amt_check.actual}").strip()
        amt_note = f"三金额有问题（{detail}）"
        amt_bad = True

    # 2. 其他检查出问题的项（简明列出）
    bad_statuses = {CheckStatus.MISMATCH, CheckStatus.MISSING, CheckStatus.NEEDS_MANUAL, CheckStatus.LOCKED}
    other_issues: list[str] = []
    for c in r.checks:
        if c.key == "vat_and_total":
            continue
        if c.status in bad_statuses:
            msg = c.detail.strip() if c.detail else f"原票:{c.expected or '-'} / ERP:{c.actual or '-'}"
            other_issues.append(f"{c.label}：{msg}")

    if not amt_bad and not other_issues:
        return "三金额正常；其余核对项全部通过", "1E7E34"

    parts = [amt_note]
    if other_issues:
        parts.append("其他问题：" + "；".join(other_issues))
    else:
        parts.append("其余核对项正常")
    return "。".join(parts), "C82333"


def generate_mode1_summary_docx(
    results: list[InspectResult],
    output_path: Path | str,
    title: str = "QuickDice ERP 模式 1 核对简报",
) -> Path:
    """生成模式 1 极简 DOCX 文档：只列 凭证号 / 发票号 / 说明（哪里有问题 + 三金额是否正常）。"""
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    total = len(results)
    ok_cnt = sum(1 for r in results if r.overall_status in ("通过", "已自动纠错"))
    issue_cnt = total - ok_cnt

    parts: list[str] = [
        _p(title, bold=True, size_half_pt=30, color="1A365D", space_after=120),
        _p(f"生成时间：{now_str}    共查看 {total} 张：全部正常 {ok_cnt} 张 ｜ 发现问题 {issue_cnt} 张",
           size_half_pt=20, color="555555", space_after=160),
    ]

    rows: list[list[tuple[str, str]]] = []
    for r in results:
        note, color = _build_mode1_brief_note(r)
        rows.append([
            (r.voucher_no or "-", "222222"),
            (r.invoice_no or "-", "222222"),
            (note, color),
        ])

    parts.append(
        _table(
            ["凭证号", "发票号", "说明（问题点与三金额核对情况）"],
            rows,
            [2100, 1900, 6100],
        )
    )

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:body>'
        + "".join(parts)
        + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="1000" w:right="900" w:bottom="1000" w:left="900"/></w:sectPr>'
        '</w:body></w:document>'
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", CONTENT_TYPES_XML)
        zf.writestr("_rels/.rels", RELS_XML)
        zf.writestr("word/_rels/document.xml.rels", DOC_RELS_XML)
        zf.writestr("word/document.xml", document_xml.encode("utf-8"))

    target = Path(output_path)
    if target.suffix.lower() != ".docx":
        target = target.with_suffix(".docx")
    if not atomic_write_bytes(target, buf.getvalue()):
        raise OSError(f"无法写入模式 1 简报 DOCX：{target}")
    return target

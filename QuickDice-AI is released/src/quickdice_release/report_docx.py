"""纯 Python DOCX 发布报告生成器（零第三方依赖，兼容任意盘符与 exFAT）。

输出符合 OOXML 标准的 .docx 文档，包含：
1. 发布总览（时间、总票数、已发布 / 已发布跳过 / 核对不通过未发布 / 失败统计）
2. 全批汇总清单
3. 逐票 9 项发布前核对与操作明细表
"""
from __future__ import annotations

from datetime import datetime
import io
from pathlib import Path
from xml.sax.saxutils import escape
import zipfile

from .models import CheckStatus, ReleaseResult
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
    CheckStatus.ALREADY_RELEASED.value: "0D6EFD",
    CheckStatus.MISMATCH.value: "C82333",
    CheckStatus.MISSING.value: "C82333",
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


def problem_note(r: ReleaseResult) -> str:
    """说明这张票哪里不对：逐项列出不通过的核对项（原发票值 vs ERP 值），再附上异常信息。"""
    bad = [c for c in r.checks if c.status in (CheckStatus.MISMATCH, CheckStatus.MISSING)]
    parts = [
        f"{c.label}：原发票={c.expected or '空'}，ERP={c.actual or '空'}" + (f"（{c.detail}）" if c.detail else "")
        for c in bad
    ]
    if r.error:
        parts.append(r.error)
    if not parts and r.actions_taken:
        parts.append("；".join(r.actions_taken))
    return "；".join(parts) or "-"


def generate_release_docx_report(
    results: list[ReleaseResult],
    output_path: Path | str,
    title: str = "QuickDice ERP 采购发票核对与发布报告",
) -> Path:
    """生成中文 DOCX 发布报告并原子写入到 output_path。"""
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    total = len(results)
    released = sum(1 for r in results if r.overall_status == "已发布")
    skipped_rel = sum(1 for r in results if r.overall_status == "已发布(跳过)")
    blocked = sum(1 for r in results if r.overall_status == "核对不通过-未发布")
    failed = sum(1 for r in results if r.overall_status in ("发布异常", "失败"))

    parts: list[str] = [
        _p(title, bold=True, size_half_pt=32, color="1A365D", space_after=140),
        _p(f"生成时间：{now_str}    运行模式：9 项全对自动发布（不通过拦截不改数据）", size_half_pt=20, color="555555", space_after=120),
        _p(
            f"本次共处理 {total} 张发票：已发布 {released} 张 ｜ 已发布(跳过) {skipped_rel} 张 ｜ 核对不通过-未发布 {blocked} 张 ｜ 异常/失败 {failed} 张",
            bold=True,
            size_half_pt=22,
            color="1A365D",
            space_after=180,
        ),
        _p("一、未发布清单（ERP 与原发票对不上或处理失败，已跳过未发布，ERP 数据未改动）", bold=True, size_half_pt=26, color="C82333", space_after=100),
    ]

    not_released = [r for r in results if r.overall_status not in ("已发布", "已发布(跳过)")]
    parts.append(
        _table(
            ["序号", "凭证号", "发票号", "备注（哪里不对）"],
            [
                [(str(i), "222222"), (r.voucher_no or "-", "222222"), (r.invoice_no or "-", "222222"), (problem_note(r), "C82333")]
                for i, r in enumerate(not_released, start=1)
            ]
            or [[("-", "555555"), ("无", "555555"), ("-", "555555"), ("全部已发布", "1E7E34")]],
            [700, 1900, 1900, 5300],
        )
    )
    parts.append(_p("", space_after=120))
    parts.append(_p("二、汇总清单", bold=True, size_half_pt=26, color="1A365D", space_after=100))

    summary_rows: list[list[tuple[str, str]]] = []
    for idx, r in enumerate(results, start=1):
        if r.overall_status == "已发布":
            sc = "1E7E34"
        elif r.overall_status == "已发布(跳过)":
            sc = "0D6EFD"
        else:
            sc = "C82333"
        note = problem_note(r) if r.overall_status not in ("已发布", "已发布(跳过)") else (
            "；".join(r.actions_taken) if r.actions_taken else "-"
        )
        summary_rows.append([
            (str(idx), "222222"),
            (r.voucher_no or "-", "222222"),
            (r.invoice_no or "-", "222222"),
            (r.overall_status, sc),
            (str(r.mismatch_count()), "C82333" if r.mismatch_count() else "1E7E34"),
            (note, "555555"),
        ])

    parts.append(
        _table(
            ["序号", "ERP 凭证号", "发票号", "发布结果", "不通过项", "执行说明"],
            summary_rows or [[("-", "555555")] * 6],
            [700, 1900, 1700, 1500, 900, 3100],
        )
    )

    parts.append(_p("", space_after=120))
    parts.append(_p("三、逐票 9 项核对与发布明细", bold=True, size_half_pt=26, color="1A365D", space_after=100))

    for idx, r in enumerate(results, start=1):
        parts.append(
            _p(
                f"{idx}. {r.voucher_no or '(无凭证号)'}  |  发票号：{r.invoice_no or '-'}  |  结果：{r.overall_status}",
                bold=True,
                size_half_pt=22,
                color="1A365D",
                space_after=80,
            )
        )
        parts.append(_p(f"原发票路径：{r.pdf_path}", size_half_pt=18, color="666666", space_after=80))
        if r.error:
            parts.append(_p(f"异常信息：{r.error}", bold=True, size_half_pt=18, color="C82333", space_after=80))

        detail_rows: list[list[tuple[str, str]]] = []
        for c in r.checks:
            color = STATUS_COLORS.get(c.status.value, "222222")
            detail_rows.append([
                (c.label, "222222"),
                (c.expected or "-", "222222"),
                (c.actual or "-", "222222"),
                (c.status.value, color),
                (c.detail or "-", "555555"),
            ])
        if detail_rows:
            parts.append(
                _table(
                    ["核对项目", "原发票/规则标准值", "ERP 实际值", "状态", "说明"],
                    detail_rows,
                    [2300, 1900, 1900, 1100, 2600],
                )
            )
        if r.actions_taken:
            parts.append(_p("执行记录：" + " → ".join(r.actions_taken), size_half_pt=18, color="0D6EFD", space_after=140))
        else:
            parts.append(_p("", space_after=100))

    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f'<w:body>{"".join(parts)}'
        '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="1000" w:right="900" w:bottom="1000" w:left="900"/></w:sectPr>'
        '</w:body></w:document>'
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", CONTENT_TYPES_XML)
        zf.writestr("_rels/.rels", RELS_XML)
        zf.writestr("word/_rels/document.xml.rels", DOC_RELS_XML)
        zf.writestr("word/document.xml", doc_xml.encode("utf-8"))

    out = Path(output_path)
    atomic_write_bytes(out, buf.getvalue())
    return out

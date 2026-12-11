"""命令行全流程入口：扫描 → AI 识别原发票出标准答案 → ERP 核对/纠错 → 导出 DOCX 并同步给桌面版。

用法示例：
  # 1. 仅扫描原发票目录
  python -m quickdice_inspect.cli --scan

  # 2. 对指定凭证号（或前 N 张）识别原发票并生成标准答案（写入 prepared-expected.json）
  python -m quickdice_inspect.cli --prepare --voucher PUR-2026-018804

  # 3. 跑通完整 ERP 核对（或核对+自动纠错），导出 DOCX 报告并同步结果给桌面版
  python -m quickdice_inspect.cli --inspect --voucher PUR-2026-018804 --mode audit_only
"""
from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path
import re
import sys

from .ai_reader import recognize_invoice_pdf
from .bridge import QuickDiceBridge
from .config import InspectConfig, load_config
from .erp_inspector import ErpInspector
from .expected import (
    _build_supplier_details,
    _normalize_date_iso,
    apply_expected_overrides,
    apply_reporting_dates,
    build_expected_for_pdf,
    load_cost_centers,
    scan_invoice_pdfs,
)
from .ledger import InspectLedger
from .models import InvoiceExpected, LineItemData
from .network_guard import ensure_radmin_lan_started
from .paths import append_text, atomic_write_text
from .report_docx import generate_docx_report
from .store import load_results_map, save_expected_list, save_results_map


def _make_logger(log_path: Path):
    atomic_write_text(log_path, f"=== QuickDice AI Inspect CLI Log ({datetime.now():%Y-%m-%d %H:%M:%S}) ===\n")

    def _log(msg: str) -> None:
        line = f"[{datetime.now():%H:%M:%S}] {msg}"
        print(line, flush=True)
        append_text(log_path, line + "\n")

    return _log


def _apply_ai_recognition(
    expected: InvoiceExpected,
    cfg: InspectConfig,
    bridge: QuickDiceBridge,
    ref_bundle=None,
    force: bool = False,
) -> InvoiceExpected:
    """用 Gemini 识别原发票 PDF，并结合参考表补齐标准答案。"""
    data = recognize_invoice_pdf(
        expected.pdf_path,
        expected.pdf_sha256,
        cfg.resolved_output_dir(),
        bridge,
        force=force,
    )
    expected.recognized = True
    if data.get("invoice_no"):
        expected.invoice_no = str(data["invoice_no"]).strip()

    inv_date = _normalize_date_iso(data.get("invoice_date"))
    v_d, i_d, s_d, e_d, d_d = apply_reporting_dates(inv_date, cfg.target_month, cfg.reporting_period)
    expected.voucher_date = v_d
    expected.invoice_date = i_d
    expected.supply_date = s_d
    expected.effective_date = e_d
    expected.due_date = d_d

    expected.supplier_name = str(data.get("supplier_name_en") or data.get("supplier_name_ar") or "").strip()
    expected.supplier_vat = re.sub(r"\D+", "", str(data.get("supplier_vat") or ""))
    expected.supplier_details = _build_supplier_details(data)

    # 结合 Suppliers.xlsx 按 VAT 优先匹配供应商代码
    if ref_bundle is not None and getattr(ref_bundle, "suppliers", None):
        ref_mod = bridge.import_module("quickdice.references")
        if ref_mod and hasattr(ref_mod, "best_match"):
            m = ref_mod.best_match(
                {"supplier_vat_number": expected.supplier_vat, "supplier_name": expected.supplier_name},
                ref_bundle.suppliers,
            )
            if m and m.code:
                expected.supplier_code = m.code

    expected.amount_total = str(data.get("amount_total") or "").strip()
    expected.vat_total = str(data.get("vat_total") or "").strip()
    expected.grand_total = str(data.get("grand_total") or "").strip()

    lines: list[LineItemData] = []
    for idx, ln in enumerate(data.get("lines") or [], start=1):
        if not isinstance(ln, dict):
            continue
        lines.append(
            LineItemData(
                row_no=idx,
                item_code=str(ln.get("item_code") or "").strip(),
                description=re.sub(r"\s+", " ", str(ln.get("description") or "")).strip(),
                unit=str(ln.get("unit") or "").strip(),
                qty=str(ln.get("qty") or "").strip(),
                unit_price=str(ln.get("unit_price") or "").strip(),
                discount=str(ln.get("discount") or "0").strip(),
                amount=str(ln.get("amount") or "").strip(),
                vat_desc=str(ln.get("vat_desc") or "").strip(),
                vat=str(ln.get("vat") or "").strip(),
                total=str(ln.get("total") or "").strip(),
            )
        )
    expected.lines = lines
    return expected


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="QuickDice AI Inspect 命令行全流程工具")
    parser.add_argument("--scan", action="store_true", help="扫描原发票目录并列出解析结果")
    parser.add_argument("--prepare", action="store_true", help="识别原发票并生成标准答案")
    parser.add_argument("--inspect", action="store_true", help="连接真实 ERP 执行核对/纠错并导出 DOCX")
    parser.add_argument("--voucher", type=str, default="", help="只处理指定凭证号（如 PUR-2026-018804 或 018804）")
    parser.add_argument("--limit", type=int, default=0, help="最多处理前 N 张（0 表示不限制）")
    parser.add_argument("--mode", type=str, default="", choices=["", "audit_only", "audit_and_fix"], help="覆盖配置中的运行模式")
    parser.add_argument("--force-ai", action="store_true", help="忽略本地缓存强制重新识别原发票")
    parser.add_argument(
        "--fix-only", type=str, default="",
        help="只修这些字段（逗号分隔）：cost_center, voucher_date, invoice_date, supply_date, effective_date, due_date, attachment；"
             "其余差异只记录不改（明细、供应商、发票号一律不动）",
    )
    parser.add_argument("--config-dir", type=str, default="", help="改用另一份 inspect-config.json 所在目录（不动界面保存的配置）")
    args = parser.parse_args(argv)

    cfg = load_config(Path(args.config_dir)) if args.config_dir else load_config()
    if args.mode:
        cfg.mode = args.mode
    if args.fix_only:
        cfg.fix_only = [k.strip() for k in args.fix_only.split(",") if k.strip()]
        print(f"[限定修正] 只修：{cfg.fix_only}", flush=True)

    if not cfg.invoices_dir or not Path(cfg.invoices_dir).is_dir():
        print(f"[错误] 原发票目录无效：{cfg.invoices_dir}", flush=True)
        return 2

    bridge = QuickDiceBridge(cfg.resolved_reuse_project())
    pdfs = scan_invoice_pdfs(cfg.invoices_dir)
    entry_cache = bridge.load_entry_data()
    cc_list = load_cost_centers(cfg.reference_dir)

    # 先按 --voucher / --limit 过滤文件列表，避免对未选中的 600+ 张 PDF 逐张算哈希与检测方向
    selected_pdfs = pdfs
    if args.voucher:
        qs = [q.strip().upper() for q in args.voucher.split(",") if q.strip()]  # 支持逗号分隔多张
        selected_pdfs = [p for p in pdfs if any(q in p.name.upper() for q in qs)]
    if args.limit > 0:
        selected_pdfs = selected_pdfs[: args.limit]

    target_items = [
        build_expected_for_pdf(p, cfg, bridge, entry_cache=entry_cache, cost_centers=cc_list)
        for p in selected_pdfs
    ]

    print(f"[扫描] 目录共 {len(pdfs)} 张 PDF，本次选中 {len(target_items)} 张。", flush=True)
    if args.scan and not args.prepare and not args.inspect:
        for idx, it in enumerate(target_items[:30], start=1):
            print(f"  {idx:3d}. {it.voucher_no or '无凭证号':16s} | {it.invoice_no:20s} | {it.reading_direction:3s} | {it.filename}")
        save_expected_list(target_items, cfg.resolved_output_dir())
        print(f"[同步] 已写入桌面端共享清单：{cfg.resolved_output_dir() / 'prepared-expected.json'}", flush=True)
        return 0

    if not target_items:
        print("[提示] 未找到匹配的发票。", flush=True)
        return 1

    # 加载参考表（Suppliers / Purchase-Accounts / Cost-Centers）
    ref_bundle = None
    ref_mod = bridge.import_module("quickdice.references")
    if ref_mod and cfg.reference_dir and Path(cfg.reference_dir).is_dir():
        ref_bundle = ref_mod.load_references(Path(cfg.reference_dir))
        print(f"[参考表] 供应商 {len(ref_bundle.suppliers)} 条，采购科目 {len(ref_bundle.purchase_accounts)} 条，成本中心 {len(ref_bundle.cost_centers)} 条。", flush=True)

    # 识别原发票（--prepare 或 --inspect 都需要标准答案）
    if args.prepare or args.inspect:
        for idx, it in enumerate(target_items, start=1):
            if not it.recognized or args.force_ai:
                print(f"[识别 {idx}/{len(target_items)}] 正在读取原发票：{it.voucher_no} | {it.filename}", flush=True)
                try:
                    _apply_ai_recognition(it, cfg, bridge, ref_bundle=ref_bundle, force=args.force_ai)
                except Exception as exc:  # noqa: BLE001 - 一张识别失败不让整批退出（2026-12-02 实测 Gemini 返回无效内容）
                    print(f"  [识别失败] {it.voucher_no}：{type(exc).__name__}: {str(exc)[:120]}；本张按未识别继续", flush=True)
            ov_changes = apply_expected_overrides(it, cfg)
            if ov_changes:
                print(f"  [人工核定] {it.voucher_no} 按 data/expected-overrides.json 覆盖：{'；'.join(ov_changes)}", flush=True)
            print(
                f"  -> 票号={it.invoice_no} | 日期={it.invoice_date} | 供应商={it.supplier_code} ({it.supplier_vat}) "
                f"| 明细={len(it.lines)}行 | VAT={it.vat_total} | Total={it.grand_total}",
                flush=True,
            )
        saved_exp = save_expected_list(target_items, cfg.resolved_output_dir())
        print(f"[同步] 标准答案已写入：{saved_exp}", flush=True)

    if not args.inspect:
        return 0

    # 执行真实 ERP 核对 / 纠错
    log_path = cfg.resolved_output_dir() / "cli-last-run.log"
    clog = _make_logger(log_path)
    erp_mod = bridge.import_module("erp_entry")
    ensure_radmin_lan_started(erp_entry_mod=erp_mod, log_fn=clog)

    inspector = ErpInspector(cfg, bridge, log_fn=clog)
    ledger = InspectLedger(cfg.resolved_output_dir())
    results_map = load_results_map(cfg.resolved_output_dir())
    batch_results = []

    for idx, it in enumerate(target_items, start=1):
        clog(f"=== [{idx}/{len(target_items)}] ERP 核对：{it.voucher_no} | {it.invoice_no} ({cfg.mode}) ===")
        res = inspector.inspect_one(it)
        ledger.record(res)
        results_map[it.voucher_no or it.filename] = res
        batch_results.append(res)
        clog(f"[结果] {res.voucher_no}: {res.overall_status}（差异 {res.mismatch_count()}，已修 {res.fixed_count()}）")
        if res.error:
            clog(f"[错误] {res.error}")
        for c in res.checks:
            clog(f"   - {c.label}: 票面={c.expected or '-'} | ERP={c.actual or '-'} => {c.status.value} {c.detail}")

    save_results_map(results_map, cfg.resolved_output_dir())
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    docx_path = generate_docx_report(
        batch_results,
        cfg.resolved_output_dir() / f"QuickDice-核对报告-{ts}.docx",
        mode_label=cfg.mode,
    )
    clog(f"[完成] 已同步结果给桌面版，DOCX 报告已输出：{docx_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""命令行发布指定凭证号（与桌面端共用同一套引擎、台账与结果文件）。

用法：
    python scripts/run_release.py PUR-2026-018804 [PUR-2026-018938 ...]
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from quickdice_release.ai_reader import recognize_invoice_pdf  # noqa: E402
from quickdice_release.bridge import QuickDiceBridge  # noqa: E402
from quickdice_release.config import load_config  # noqa: E402
from quickdice_release.erp_releaser import ErpReleaser  # noqa: E402
from quickdice_release.expected import (  # noqa: E402
    apply_expected_overrides,
    apply_recognition_to_expected,
    build_expected_for_pdf,
    load_cost_centers,
)
from quickdice_release.ledger import ReleaseLedger  # noqa: E402
from quickdice_release.network_guard import ensure_radmin_lan_started  # noqa: E402
from quickdice_release.paths import append_text  # noqa: E402
from quickdice_release.report_docx import generate_release_docx_report  # noqa: E402
from quickdice_release.store import load_expected_list, load_results_map, save_results_map  # noqa: E402


def main(argv: list[str]) -> int:
    vouchers = [v.strip().upper() for v in argv if v.strip()]
    if not vouchers:
        print("请提供至少一个凭证号")
        return 2

    cfg = load_config(ROOT / "data")
    out_dir = cfg.resolved_output_dir()
    log_file = out_dir / "release-run.log"

    def log(msg: str) -> None:
        line = f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"
        print(line, flush=True)
        append_text(log_file, line + "\n")

    items = load_expected_list(out_dir)
    by_vno = {x.voucher_no.upper(): x for x in items if x.voucher_no}
    bridge = QuickDiceBridge(cfg.resolved_reuse_project(), cfg.resolved_inspect_project())
    entry_cache = bridge.load_entry_data()
    cc_list = load_cost_centers(cfg.reference_dir)
    log(f"[CLI] 成本中心表 {len(cc_list)} 条；待处理：{', '.join(vouchers)}")

    erp_mod = bridge.import_module("erp_entry")
    if erp_mod is None:
        log("[CLI] 无法加载 erp_entry 模块，停止")
        return 1
    ensure_radmin_lan_started(erp_entry_mod=erp_mod, log_fn=log)

    releaser = ErpReleaser(cfg, bridge, log_fn=log)
    ledger = ReleaseLedger(out_dir)
    results_map = load_results_map(out_dir)
    done = []

    for vno in vouchers:
        old = by_vno.get(vno)
        if old is None:
            log(f"[CLI] 扫描清单里找不到 {vno}，跳过")
            continue
        exp = build_expected_for_pdf(
            Path(old.pdf_path), cfg, bridge, entry_cache=entry_cache, cost_centers=cc_list, check_orientation=False
        )
        if not exp.recognized or not exp.invoice_date or not exp.invoice_no:
            log(f"[读原发票] {exp.filename}")
            try:
                rec = recognize_invoice_pdf(exp.pdf_path, exp.pdf_sha256, out_dir, bridge)
            except Exception as exc:  # noqa: BLE001 - 一张识别失败只跳过这一张（不过账），不让整批退出
                log(f"[结果] {vno} → 识别失败-未发布 {type(exc).__name__}: {str(exc)[:200]}")
                continue
            apply_recognition_to_expected(exp, rec, cfg)
        ov_changes = apply_expected_overrides(exp, cfg)
        if ov_changes:
            log(f"[人工核定] {vno} 按 data/expected-overrides.json 覆盖：{'；'.join(ov_changes)}")
        log(
            f"[标准答案] {vno} | 发票号={exp.invoice_no} | 日期 V/I/S/E/D="
            f"{exp.voucher_date}/{exp.invoice_date}/{exp.supply_date}/{exp.effective_date}/{exp.due_date} | "
            f"采购帐户={exp.purchase_account or '(未指定)'} | 成本中心={exp.cost_center or exp.cost_center_skip_reason}"
        )
        res = releaser.release_one(exp)
        ledger.record(res)
        results_map[vno] = res
        save_results_map(results_map, out_dir)
        done.append(res)
        log(f"[结果] {vno} → {res.overall_status} {res.error}")
        for c in res.checks:
            log(f"    - {c.label}: 期望={c.expected!r} 实际={c.actual!r} → {c.status.value} {c.detail}")
        for a in res.actions_taken:
            log(f"    * {a}")

    if done:
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        p = generate_release_docx_report(done, out_dir / f"QuickDice-发布报告-{ts}.docx")
        log(f"[报告] {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

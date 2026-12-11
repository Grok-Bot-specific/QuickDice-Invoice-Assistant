"""批量录入驱动：逐票执行 + 计时 + 异常收集 + 现场清场。

用法：
    python scripts/batch_entry.py --invoices GAMMA-2026-00762,INV-008
    python scripts/batch_entry.py --invoices all

每票结束打印耗时；全部结束写 docs/phase3/BATCH-RUN.json。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import erp_entry  # noqa: E402
from pywinauto import Desktop  # noqa: E402
from quickdice.erp import entrydata  # noqa: E402
from quickdice.erp.selfcheck import dms_drives, local_drives, run as selfcheck_run  # noqa: E402
from quickdice.erp.input_method import InputGuard  # noqa: E402
from quickdice.paths import DATA_DIR, EXTRACTION_DIR, OUTPUT_DIR  # noqa: E402

OUT = OUTPUT_DIR / "BATCH-RUN.json"


def completed_invoices() -> set[str]:
    """读上批记录里已经成功保存的票号。

    ``--invoices all`` 用它排除已录入的票，避免同一张票在 ERP 里重复建凭证。
    要强制重录时显式传票号，或用 ``--force``。
    """
    try:
        data = json.loads(OUT.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    return {
        str(row.get("invoice"))
        for row in data.get("results") or []
        if row.get("ok") and row.get("voucher_no")
    }


def _unattended_flag() -> Path:
    from quickdice.paths import DATA_DIR
    return DATA_DIR / "erp-unattended.flag"


def _unattended_skip_file() -> Path:
    from quickdice.paths import DATA_DIR
    return DATA_DIR / "erp-unattended-skip.json"


def unattended() -> bool:
    """无人值守（用户 2026-11-24 睡前要求）：遇到没见过的弹窗 / 错误，截图后跳过这张、继续录其他的，不整批停下。
    开关是 data/erp-unattended.flag（有人值守时删掉，恢复「出问题就停下等人」）。"""
    try:
        return _unattended_flag().is_file()
    except OSError:
        return False


def unattended_skipped() -> set:
    try:
        return set(json.loads(_unattended_skip_file().read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return set()


def remember_unattended_skip(key: str) -> None:
    """无人值守跳过的票记下来：重启批次时不再重录（上传后跳过的票已占凭证号，重录会重复）。"""
    from quickdice.paths import atomic_write_text
    done = unattended_skipped() | {key}
    atomic_write_text(_unattended_skip_file(), json.dumps(sorted(done), ensure_ascii=False, indent=1))


def snapshot(key: str, reason: str) -> str:
    """出问题时截全屏留证，返回文件路径。"""
    try:
        import re as _re
        from PIL import ImageGrab
        folder = OUTPUT_DIR / "screens"
        folder.mkdir(parents=True, exist_ok=True)
        safe = _re.sub(r'[\\/:*?"<>|\s]+', "_", key)[:60]
        path = folder / f"{time.strftime('%Y%m%d-%H%M%S')}-{safe}.png"
        ImageGrab.grab(all_screens=True).save(path)
        print(f"  [screen] 已截图：{path}（{reason[:60]}）", flush=True)
        return str(path)
    except Exception as exc:
        print(f"  [screen] 截图失败：{type(exc).__name__}: {exc}", flush=True)
        return ""


def stale_data_reason(data, picks, company: str) -> str:
    """录入数据没按当前公司的规则生成时，返回中文原因（符合规则返回空串）。

    2026-12-03 通宵：数据是绕过界面生成的，没带「发票编码规则」和申报月份，77 张票因此编码没按规则发、
    跨月票凭证日期录错。这里在开工前拦住，不让错数据进 ERP。
    """
    import sqlite3
    from quickdice.paths import DATA_DIR
    try:
        db = sqlite3.connect((DATA_DIR / "quickdice.sqlite3").as_uri() + "?mode=ro", uri=True)
        try:
            row = db.execute("select id, config from companies where name=? collate nocase", (company,)).fetchone()
            if not row:
                return ""
            off = {r[0] for r in db.execute(
                "select name from stock_rules where company_id=? and enabled=0 and replacement<>''", (row[0],))}
        finally:
            db.close()
        config = json.loads(row[1] or "{}")
    except (sqlite3.Error, ValueError):
        return ""
    groups = [k for k in picks if any(line.get("stock_group") in off for line in data[k].get("lines") or [])]
    month = config.get("target_month") if config.get("period") == "月报" else ""
    dates = [k for k in picks if month and str(data[k].get("voucher_date") or month)[:7] != month]
    parts = []
    if groups:
        parts.append(f"{len(groups)} 张还在用已停用的 Stock Group（如 {groups[0]}）")
    if dates:
        parts.append(f"{len(dates)} 张凭证日期不在申报月份 {month}（如 {dates[0]}）")
    return "；".join(parts)


def split_keys(text, data):
    """逗号分隔的票号 → 列表。票号本身可能带逗号（2026-11-25 实测识别成「9,424」），
    按逗号切开后尽量把相邻几段拼回数据里存在的票号；拼不上的段原样保留（照旧报「数据里没有」）。"""
    parts = [s.strip() for s in str(text or "").split(",")]
    out, i = [], 0
    while i < len(parts):
        hit = None
        for j in range(min(len(parts), i + 6), i + 1, -1):     # 先试最长的拼法
            joined = ",".join(parts[i:j])
            if joined in data:
                hit = (joined, j)
                break
        if hit:
            out.append(hit[0])
            i = hit[1]
            continue
        if parts[i]:
            out.append(parts[i])
        i += 1
    return out


# R-103（用户 2026-12-06）：通宵无人值守，卡顿 / 弹窗 / 前台被抢这类「等一下就好」的问题不能跳票。
# 上传前失败没占凭证号：清场、关挡路弹窗、等卡顿过去，原票从头重录。等待秒数依次取，用完才算失败。
PRE_UPLOAD_RETRY_WAITS = (30, 90)
# 这些异常各有专门处理（跳过 / 暂停 / 整批停），不进重录
PASS_THROUGH = (erp_entry.SkipInvoice, erp_entry.NeedsHumanReview, erp_entry.StagingResidue,
                erp_entry.HumanTakeover, erp_entry.keys.StopRequested)
# 录入数据本身有问题，重来多少次结果都一样
DATA_ERRORS = ("不是 L 开头", "录入数据里", "带千分位", "日期格式", "强制新建供应商失败")


# R-107（用户 2026-12-06）：暂停要立刻停住键鼠、终止要及时、勾选要实时生效
STOP_FLAG = erp_entry.DATA_DIR / "erp-stop.flag"          # 界面点「停止」写它
SELECTION_FILE = erp_entry.DATA_DIR / "erp-selection.json"  # 界面勾选变化时写当前勾选
_STOP = {"acked": False, "paused_logged": False}


def entry_gate() -> None:
    """录票进程的输入闸门（keys.set_gate 登记）：每一次键鼠输入之前调用。

    - 暂停开关在：停在这里等，下一下键鼠都不动；
    - 停止开关在、且本票还没上传：抛 StopRequested，放弃本单（没占凭证号）；
      已上传：不打断，把这张保存完，回到批处理循环开头再停（不留占号的半截单据）。"""
    while erp_entry.PAUSE_FLAG.is_file() and not STOP_FLAG.is_file():
        if not _STOP["paused_logged"]:
            print("  [暂停] 键鼠已停在下一个动作之前，点「继续」接着录", flush=True)
            _STOP["paused_logged"] = True
        time.sleep(0.3)
    if _STOP["paused_logged"]:
        print("  [继续] 已恢复", flush=True)
        _STOP["paused_logged"] = False
    if STOP_FLAG.is_file() and not _STOP["acked"] and not getattr(erp_entry, "STAGE", {}).get("uploaded"):
        raise erp_entry.keys.StopRequested("用户点了停止：本票还没上传，放弃本单")


def read_selection():
    """界面当前勾选的票号列表；文件不在 / 读不了返回 None（= 按开工时的清单跑）。
    只有界面启动的录票才读（环境变量 QUICKDICE_LIVE_SELECTION=1），命令行跑批不受遗留文件影响。"""
    import os
    if os.environ.get("QUICKDICE_LIVE_SELECTION") != "1":
        return None
    try:
        return [str(k) for k in json.loads(SELECTION_FILE.read_text("utf-8")).get("keys") or []]
    except Exception:
        return None


def live_add_reason(key, data, company) -> str:
    """半路新勾选的票能不能加进本批：返回不能加的原因，空串 = 可以。和开工时同一口径。"""
    if key not in data:
        return "录入数据里没有这张票"
    entry = data[key] or {}
    if key in unattended_skipped():
        return "在不再重录名单里"
    errors = [d.get("text") for d in entry.get("issue_details") or []
              if isinstance(d, dict) and d.get("level") == "error"]
    if errors:
        return "必须核对：" + "；".join(str(e) for e in errors)[:80]
    try:
        from quickdice.erp import ledger as _ledger
        hit = _ledger.check(key, entry.get("supplier_vat") or "", company=company)
        if hit.get("level") != "none":
            return "台账显示已录（疑似重复）"
    except Exception as exc:
        return f"查重失败：{type(exc).__name__}"
    return ""


def enter_once(data, key, args):
    """录一张票；表单没加载好（FormBroken）就放弃本单、重开新表单再录一次（用户 2026-11-24）。"""
    try:
        return erp_entry.enter(data, key, save=not args.no_save)
    except erp_entry.FormBroken as exc:
        print(f"  [retry] {exc}；放弃本单、重开新表单重录一次", flush=True)
        if not cleanup():
            raise RuntimeError("表单加载失败后残留表单关不掉，无法重开") from exc
        erp_entry.FORM_RELOAD = False
        return erp_entry.enter(data, key, save=not args.no_save)


def pre_upload_retry_reason(exc, attempt, previous="") -> str:
    """返回「不重录」的原因；空串 = 可以原票重录。previous = 上一次失败的说明（同一张票）。"""
    if getattr(erp_entry, "STAGE", {}).get("uploaded"):
        return "已点过上传，凭证号已占用，不能重录（会重复）"
    if attempt >= len(PRE_UPLOAD_RETRY_WAITS):
        return f"已原票重录 {attempt} 次仍失败"
    text = str(exc)
    if previous and previous == text:
        # 12-06 实测 00274406_1074：三次都是「供应商代码 L02373 回读为空」，卡顿不会每次失败得一模一样
        return "重录后失败原因和上一次一模一样，不像卡顿，不再重来"
    if any(k in text for k in DATA_ERRORS):
        return "录入数据本身有问题，重来结果一样"
    try:
        if erp_entry.database_down():
            return "ERP 连不上数据库，交给断库流程（排队尾、等恢复）"
    except Exception:
        pass
    return ""


def recover_for_retry(wait: float) -> None:
    """重录前清现场：关残留表单 / 窗口、点掉挡路弹窗（含「Close the application?」只点 Cancel），再等卡顿过去。"""
    for step in ("重录前清场", "重录前再清一次"):
        try:
            erp_entry.dismiss_close_app_confirm(step, force=True)
            erp_entry.clear_blockers(step)
        except Exception as exc:
            print(f"  [warn] {step}：{type(exc).__name__}: {exc}", flush=True)
        if cleanup():
            break
    time.sleep(wait)
    erp_entry.FORM_RELOAD = False
    getattr(erp_entry, "STAGE", {})["uploaded"] = False


def cleanup() -> bool:
    """关闭残留表单/Inventory，回到 Register。

    表单必须用 Back 退出：对 Edit Form 发 WM_CLOSE 会让 ERP 弹出自绘的
    "Close the application?"（不是 #32770，drain_dialogs 抓不到），整批被永久阻塞。
    主程序窗口（标题含 QuickDice ERP）任何情况都不关闭。
    """
    desktop = Desktop(backend="win32")
    # ERP 长时间空闲后可能挂着「Close the application?」：先点 Cancel，否则整个 ERP 会被关掉（R-71）
    try:
        erp_entry.dismiss_close_app_confirm("清场")
    except Exception:
        pass
    for _ in range(3):
        targets = []
        form = None
        for win in desktop.windows():
            try:
                title = win.window_text() or ""
            except Exception:
                continue
            if "QuickDice ERP" in title:
                continue
            if "VAT Purchase Edit Form" in title:
                form = form or win
            elif ("Inventory List" in title or "Document Viewer" in title
                  # 2026-11-24 实测残留：查询页「VAT Purchase Register with Details」（误点打开，会被误认成列表页）、
                  # 没保存成的「Create / Edit Ledger Account」（新建供应商被 ERP 拒绝）。两者关掉都不会写入数据；
                  # 若问是否保存，下面的弹窗处理只点 否 / No / 取消
                  or "with Details" in title or "Detailed Register" in title
                  or "Ledger Account" in title):
                targets.append(win)
        if not targets and form is None:
            return True
        for win in targets:
            try:
                win.close()
            except Exception:
                pass
        if form is not None:
            try:
                # 必须用 Back 放弃：WM_CLOSE 会被 ERP 当保存。可能同时开着多个表单（后开的是模态的），逐个关
                if not erp_entry.discard_all_forms():
                    print("  [cleanup] 残留表单无法放弃，请手工 Back 退出（可能含未保存数据）", flush=True)
                else:
                    print("  [cleanup] 残留表单 -> Back 放弃", flush=True)
            except Exception:
                pass
        time.sleep(1.2)
        for box in list(desktop.windows()):
            try:
                if box.class_name() != "#32770":
                    continue
                buttons = [c for c in box.descendants() if c.class_name() == "Button"]
                pick = None
                for button in buttons:
                    label = (button.window_text() or "").strip().lower()
                    if "no" in label or "cancel" in label or "否" in label or "取消" in label:
                        pick = button
                        break
                # 认不出按钮就不点：默认点第一个可能落在 Close，会关掉整个 ERP 丢单
                if pick is None:
                    print("  [cleanup] 弹窗按钮无法判定，跳过（不盲点）", flush=True)
                    continue
                print(f"  [cleanup] 弹窗 -> 点击 {pick.window_text()!r}", flush=True)
                pick.click_input()
            except Exception:
                pass
        time.sleep(0.8)
    return False


def current_company_name(explicit: str = "") -> str:
    """取当前公司名：命令行参数 → 环境变量 → UI 状态库里上次选中的公司。"""
    import os
    import sqlite3

    if explicit:
        return explicit.strip()
    env = (os.environ.get("QUICKDICE_COMPANY") or "").strip()
    if env:
        return env
    try:
        state = sqlite3.connect((DATA_DIR / "ui-state.sqlite3").as_uri() + "?mode=ro", uri=True)
        row = state.execute(
            "select value from ui_preferences where key='last_company'").fetchone()
        state.close()
        company_id = json.loads(row[0]) if row and row[0] else None
        db = sqlite3.connect((DATA_DIR / "quickdice.sqlite3").as_uri() + "?mode=ro", uri=True)
        found = db.execute("select name from companies where id=?", (company_id,)).fetchone()
        db.close()
        return (found[0] if found else "") or ""
    except Exception:
        return ""


def verify_account(explicit: str = ""):
    """比对 ERP 标题里的公司与配置公司；不一致返回退出码，一致返回 None。"""
    from quickdice.ui.erp_account_guard import check

    company = current_company_name(explicit)
    if not company:
        print("  账套核验跳过（未指定公司，也没有历史选择）", flush=True)
        return None
    result = check(company)
    print(f"  账套核验：{result.detail}", flush=True)
    if not result.ok:
        print("  ERP 账套与当前公司不一致，已中止。切到正确账套后再跑。", flush=True)
        return 3
    return None


def prepare_environment(company: str) -> None:
    """注入建档台账追加所需的环境变量。

    ``erp_entry.append_reference_supplier`` 靠 QUICKDICE_COMPANY 与
    QUICKDICE_REFERENCE_ROOT 定位 Suppliers.xlsx；缺任一个就静默跳过追加，
    下次同一家供应商又会被判成新供应商，重复建档。
    """
    import os
    import sqlite3

    if company:
        os.environ.setdefault("QUICKDICE_COMPANY", company)
    config = {}
    company_id = ""
    try:
        db = sqlite3.connect((DATA_DIR / "quickdice.sqlite3").as_uri() + "?mode=ro", uri=True)
        row = db.execute("select id, config from companies where name=?", (company,)).fetchone()
        db.close()
        if row:
            company_id = str(row[0])
            config = json.loads(row[1]) if row[1] else {}
    except Exception:
        config = {}
    if company_id:
        # 明细 UIA 读不到时要用公司 id 选模型、取 API Key（AI 读截图兜底）
        os.environ.setdefault("QUICKDICE_COMPANY_ID", company_id)
    root = str(config.get("reference_root") or "").strip()
    if root and Path(root).is_dir():
        os.environ.setdefault("QUICKDICE_REFERENCE_ROOT", root)
        print(f"  台账目录：{root}", flush=True)
    else:
        print("  [warn] 未取到参考资料目录，新建供应商后台账不会追加", flush=True)


def blank_voucher_opener(voucher_no: str):
    """R-126（用户 2026-12-08）：返回「打开指定空白凭证」的函数，给 erp_entry.enter 的第 1 步用。

    打开方法复用检查应用 QuickDice-AI-inspect 的 ErpVoucherLocator（Register 搜索栏输凭证号 → 右键 Edit Invoice，
    检查应用每天在用）。打开后两道保险，任何一道不过都 Back 放弃并报错，绝不往有内容的凭证里写：
      1. 读到的凭证号不是指定的这张；
      2. 凭证不是空白：供应商代码或发票号有值。
    """
    inspect_src = ROOT.parent / "QuickDice-AI-inspect" / "src"
    if str(inspect_src) not in sys.path:
        sys.path.insert(0, str(inspect_src))
    from quickdice_inspect.erp_locator import ErpVoucherLocator

    def _open():
        loc = ErpVoucherLocator(erp_entry, log_fn=lambda m: print(f"  {m}", flush=True)).open_voucher(voucher_no)
        if not loc.ok or loc.form_window is None:
            raise RuntimeError(f"打不开空白凭证 {voucher_no}：{loc.message}")
        form = loc.form_window
        erp_entry.activate(form, maximize=True)
        time.sleep(6.0)
        got = str(erp_entry.read_voucher_no(form) or "").strip().upper()
        supplier = str(erp_entry.read_supplier_code(form) or "").strip()
        invoice = str(erp_entry.read_near(form, 150, 174) or "").strip()
        problem = ""
        if got and got != voucher_no:
            problem = f"打开的是 {got}，不是 {voucher_no}"
        elif supplier or invoice:
            problem = f"{voucher_no} 不是空白凭证（供应商 {supplier!r}，发票号 {invoice!r}）"
        if problem:
            erp_entry.discard_form(form)
            raise RuntimeError(f"补空白凭证中止：{problem}，已 Back 放弃，没有写入")
        print(f"  [info] {voucher_no} 已打开，确认是空白凭证（供应商、发票号都空）", flush=True)
        return form

    return _open


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--invoices", default="all", help="逗号分隔票号，或 all")
    parser.add_argument("--exclude", default="", help="额外排除的票号，逗号分隔")
    parser.add_argument("--order", choices=("asc", "desc"), default="asc",
                        help="录入顺序：按子文件夹名、文件名升序 / 降序（与界面待录发票列表一致）")
    parser.add_argument("--force", action="store_true", help="all 时连已成功录入的票也重跑")
    parser.add_argument("--skip-cleanup", action="store_true")
    parser.add_argument("--no-save", action="store_true",
                        help="演练：走完全流程但不保存，用来看核对/重建是否正常")
    parser.add_argument("--company", default="", help="当前公司名，用于账套核验")
    parser.add_argument("--check-only", action="store_true", help="只做自检与账套核验，不录入")
    parser.add_argument("--check-duplicates", action="store_true",
                        help="只查重复：拿本批票号与已录台账比对，列出疑似重复后退出")
    parser.add_argument("--history-root", action="append", default=[],
                        help="已录发票的历史目录（可多次给），会给台账做增量登记")
    parser.add_argument("--move-duplicates", action="store_true",
                        help="与 --check-duplicates 合用：把确认重复的源 PDF 移到桌面「重复发票」文件夹")
    parser.add_argument("--fill-voucher", default="",
                        help="R-126：把这一张票录进指定的空白凭证（PUR-…），不点 Add New；只允许单张")
    args = parser.parse_args()

    data = json.loads(erp_entry.DATA.read_text(encoding="utf-8"))
    if args.fill_voucher:
        if args.invoices == "all" or len(split_keys(args.invoices, data)) != 1:
            print("--fill-voucher 只能配一张票（--invoices 给一个票号）", flush=True)
            return 2
        erp_entry.OPEN_EXISTING_FORM = blank_voucher_opener(args.fill_voucher.strip().upper())
        print(f"  补空白凭证模式：{args.invoices} 录进 {args.fill_voucher}", flush=True)
    if args.invoices == "all":
        skip = set() if args.force else completed_invoices()
        skip |= {s.strip() for s in args.exclude.split(",") if s.strip()}
        picks = [key for key in data if key not in skip]
        if skip:
            print(f"  跳过已录入/显式排除：{sorted(skip)}", flush=True)
    else:
        picks = split_keys(args.invoices, data)
        skip = set(split_keys(args.exclude, data))
        picks = [key for key in picks if key not in skip]
    # 上传后跳过的票（凭证号已占用）不论是否无人值守都不再重录，防止重复凭证；人工核对处理后从
    # data/erp-unattended-skip.json 里删掉这张即可重新参与录入
    already = unattended_skipped()
    dropped = [key for key in picks if key in already]
    if dropped:
        picks = [key for key in picks if key not in already]
        print(f"  [skip] 上传后跳过、待人工核对的票不再重录 {dropped}（处理后从 data/erp-unattended-skip.json 删除）", flush=True)
    if not picks:
        print("没有需要录入的票（全部已成功录入？用 --force 重跑）", flush=True)
        return 0
    missing = [key for key in picks if key not in data]
    if missing:
        print(f"数据里没有这些票：{missing}")
        return 2
    # R-73（用户 2026-11-25）：凭证号按录入先后连续发放，录票顺序要跟用户手工的顺序一致——
    # 按子文件夹名、再按文件名升序（用户从上往下一个文件夹一个文件夹录）。原来按数据顺序，恰好是倒序
    def _order(key):
        src = Path(str(data[key].get("source_pdf") or ""))
        if src.parent.name.lower() == "corrected":          # 方向矫正后的副本放在 <文件夹>/corrected/ 下
            src = src.parent.parent / src.name
        return (str(src.parent).lower(), src.name.lower())
    desc = args.order == "desc"
    picks = sorted(picks, key=_order, reverse=desc)
    print(f"  录入顺序（按文件夹、文件名{'降序' if desc else '升序'}，与待录发票列表一致）：{', '.join(picks)}", flush=True)

    # 已录台账：跨期查重。9 月可能已经把 10 月的票录过，这里先比一遍再决定录不录。
    from quickdice.erp import ledger as _ledger
    from quickdice.erp.history_scan import scan as _scan_history

    # 台账按公司名绑定（2026-11-22 用户要求）：换公司就用那家公司的台账
    _company_name = current_company_name(args.company)
    # 每批开始前自动增量扫描登记过的历史目录（文件名即可判断，几秒钟），
    # 让已录台账跟上「录完改名为 PUR-…=日期=票号.pdf」的新文件；不再依赖人工点「检查重复发票」
    _roots = list(args.history_root or []) or list(_ledger.load(company=_company_name).get("scanned_roots") or [])
    if _roots:
        print(f"  已录台账（{_company_name or '全局'}）：增量扫描历史目录 {len(_roots)} 个…", flush=True)
        try:
            _scanned = _scan_history(_roots)
            _merged = _ledger.merge_history(_scanned["entries"], _roots, company=_company_name)
            print(f"  历史扫描：{_scanned['stats']} → 台账新增 {_merged['added']}，共 {_merged['total']} 条", flush=True)
        except Exception as exc:
            print(f"  [error] 历史目录扫描失败：{type(exc).__name__}: {exc}（查重只能用现有台账）", flush=True)
    else:
        print("  [warn] 已录台账没有登记历史目录，跨期查重只能依赖本应用自己的录入记录", flush=True)

    _dups = _ledger.check_batch(
        [{"invoice_no": key, "supplier_vat": (data[key].get("supplier_vat") or "")} for key in picks],
        company=_company_name,
    )
    # 本地文件名为主（2026-11-22 用户要求）：识别票号读错时（ALPHA-DMO vs 文件名 DEMO），
    # 再用源文件名里的票号查一次，命中也算重复
    from quickdice.erp import naming_rules as _naming
    _hit_keys = {d["invoice"]["invoice_no"] for d in _dups}
    for key in picks:
        if key in _hit_keys:
            continue
        stem = Path(str(data[key].get("source_pdf") or "")).stem
        file_no = ((_naming.try_parse(stem) or {}).get("invoice_no") or "") if stem else ""
        if file_no and _ledger.match_key(file_no) != _ledger.match_key(key):
            hit = _ledger.check(file_no, data[key].get("supplier_vat") or "", company=_company_name)
            if hit["level"] != "none":
                _dups.append({"invoice": {"invoice_no": key, "file_invoice_no": file_no}, **hit})

    if args.check_duplicates:
        print()
        print("===== 重复检查 =====")
        if not _dups:
            print(f"  {len(picks)} 张票在台账里都没有记录，可以全部录入")
        for item in _dups:
            key = item["invoice"]["invoice_no"]
            hit = item["hits"][0]
            print(f"  [{item['level'].upper()}] {key}")
            print(f"        历史：凭证 {hit.get('voucher_no') or '(无)'} "
                  f"日期 {hit.get('invoice_date') or '?'} 证据 {hit.get('evidence') or '?'}")
            if hit.get("source_pdf"):
                print(f"        文件：{hit['source_pdf']}")
        if _dups and args.move_duplicates:
            import shutil
            from pathlib import Path as _P
            target_dir = _P.home() / "Desktop" / "重复发票"
            target_dir.mkdir(parents=True, exist_ok=True)
            moved = 0
            for item in _dups:
                key = item["invoice"]["invoice_no"]
                src = _P(data[key].get("source_pdf") or "")
                if not src.is_file():
                    print(f"  [skip] 源文件不存在：{src}")
                    continue
                dest = target_dir / src.name
                if dest.exists():
                    dest = target_dir / f"{src.stem}-{int(time.time())}{src.suffix}"
                try:
                    shutil.move(str(src), str(dest))
                    moved += 1
                    print(f"  [moved] {src.name} → {dest}")
                except OSError as exc:
                    print(f"  [fail] 移动 {src.name}：{exc}")
            print(f"  已移动 {moved} 个文件到 {target_dir}")
        return 0

    # N5（2026-11-22 用户确认）：正式跑批也要用查重结果。原来 _dups 只在 --check-duplicates
    # 时打印，正常录票照录不误 → 已录的票在 ERP 重复建凭证。确定重复、疑似重复一律跳过，
    # 写进跑批记录并以 [error] 告警（宁可漏录待人工补，也不重复建凭证）。--force 可强制照录。
    dup_results = []
    if _dups and not args.force:
        print("\n===== 已录查重：以下票跳过 =====", flush=True)
        for item in _dups:
            key = item["invoice"]["invoice_no"]
            hit = item["hits"][0]
            tag = "确定重复" if item["level"] == "exact" else "疑似重复"
            text = (f"{tag}：台账显示已录（凭证 {hit.get('voucher_no') or '无'}"
                    + (f"，文件 {Path(hit['source_pdf']).name}" if hit.get("source_pdf") else "") + "），已跳过未录")
            print(f"  [error] {key} {text}", flush=True)
            dup_results.append({
                "invoice": key, "seconds": 0.0, "ok": False, "error": f"DUPLICATE: {text}",
                "voucher_no": "", "skipped": True, "warnings": [text],
                "supplier": (data[key].get("supplier_name") or "").strip(),
                "supplier_status": data[key].get("supplier_status") or "",
                "total": str(data[key].get("invoice_total") or ""), "currency": "",
            })
        skipped_keys = {r["invoice"] for r in dup_results}
        picks = [key for key in picks if key not in skipped_keys]
    # N11（2026-11-22 用户确认）：有「必须核对」级问题的票不自动录，跳过并告警。
    # 界面已默认不勾；这里再守一道，命令行 --invoices all 也一样。--force 可强制照录。
    if not args.force:
        blocked = []
        for key in picks:
            errors = [d.get("text") for d in data[key].get("issue_details") or []
                      if isinstance(d, dict) and d.get("level") == "error"]
            if errors:
                blocked.append(key)
                text = "必须核对，未自动录入：" + "；".join(str(e) for e in errors)
                print(f"  [error] {key} {text}", flush=True)
                dup_results.append({
                    "invoice": key, "seconds": 0.0, "ok": False, "error": f"NEEDS_REVIEW: {text}",
                    "voucher_no": "", "skipped": True, "warnings": [text],
                    "supplier": (data[key].get("supplier_name") or "").strip(),
                    "supplier_status": data[key].get("supplier_status") or "",
                    "total": str(data[key].get("invoice_total") or ""), "currency": "",
                })
        picks = [key for key in picks if key not in set(blocked)]
    if dup_results and not picks:
        print("  本批的票全部被跳过（已录 / 必须核对），没有需要录入的票。", flush=True)
        save_batch_record(dup_results, RUN_ID)
        return 1

    stale = stale_data_reason(data, picks, current_company_name(args.company) or "")
    if stale and not args.force:
        print(f"  [error] 录入数据没按当前规则生成：{stale}。请在应用里点「刷新清单」重新生成后再录。", flush=True)
        return 4

    # 跑批前先自检：RADMIN 链路（以网络盘可写为准）、磁盘空间、ERP 进程、屏幕与 DPI。
    # 附件网络盘自动识别（以前写死 C/D/E/Q，别的电脑没有这些盘就录不了票）。
    from quickdice.ui.erp_account_guard import read_erp_title
    dms = dms_drives(read_erp_title())
    check_results, allowed = selfcheck_run(local_drives() + dms, tuple(Path(f"{letter}:\\") for letter in dms))
    print("\n===== 启动自检 =====", flush=True)
    for item in check_results:
        print(f"  {item.line()}", flush=True)
    if not allowed:
        print("  自检未通过，已中止。修复后再跑批。", flush=True)
        return 2

    # 账套核验：ERP 当前登录的公司必须与配置一致，否则整批拒绝运行。
    # GUI 里有同样的检查，但命令行跑批会绕过它——这里补上。
    account = verify_account(args.company)
    if account is not None:
        return account

    # 建档后台账追加依赖这两个环境变量，缺了会静默跳过
    prepare_environment(current_company_name(args.company))

    # 开工预检：确认 Add New 真的点得到（用户 2026-12-05：ERP 闲置后弹「Close the application?」，
    # 点 Add New 白点，88 张一直跳过）。点不到先自动清障再查；清不掉就不开工，写清原因
    # R-107：登记输入闸门（暂停即停键鼠、停止及时生效）；上一次残留的停止开关先清掉
    try:
        STOP_FLAG.unlink(missing_ok=True)
    except OSError:
        pass
    erp_entry.keys.set_gate(entry_gate)
    print("\n===== ERP 开工预检 =====", flush=True)
    blocked = erp_entry.ensure_add_new_ready("开工预检", rounds=3, check_text=True)
    if blocked:
        print(f"  [PAUSE] ERP 现在点不了 Add New：{blocked}", flush=True)
        print("  未开始录票（没有占用任何凭证号）。请让 ERP 回到 VAT Purchase Register 页、关掉挡着的弹窗后再开始。", flush=True)
        save_batch_record(list(dup_results), RUN_ID)
        return 5
    print("  [OK  ] Register 页可用，Add New 没被挡住", flush=True)
    if args.check_only:
        print("  自检与账套核验通过，未执行录入。", flush=True)
        return 0

    results = list(dup_results)          # 查重跳过的票也进跑批记录与汇总
    db_retried = set()
    open_fails = 0                       # 连续「打不开编辑表单」的张数（见循环末尾）
    halted = False                       # R-97：中途整批停下 → 跑批记录不标「已跑完」，界面不挪未录票
    done_keys: set = set()
    for index, key in enumerate(picks, 1):
        # R-107：每张票开始前先看「停止」和界面当前勾选
        if STOP_FLAG.is_file():
            print(f"\n  [停止] 用户点了停止：{key} 起的票不再录（已录的不受影响）", flush=True)
            halted = True
            break
        selection = read_selection()
        if selection is not None:
            for extra in selection:
                if extra in picks or extra in done_keys:
                    continue
                why = live_add_reason(extra, data, _company_name)
                if why:
                    print(f"  [勾选] {extra} 新勾选，但不能加进本批：{why}", flush=True)
                    done_keys.add(extra)
                else:
                    picks.append(extra)
                    print(f"  [勾选] {extra} 新勾选，已排到本批最后", flush=True)
            if key not in selection:
                print(f"\n  [勾选] {key} 已取消勾选，跳过", flush=True)
                done_keys.add(key)
                continue
        done_keys.add(key)
        print(f"\n===== [{index}/{len(picks)}] {key} =====", flush=True)
        # 缺供应商代码不再跳过：改走新建供应商流程（填好后停在 Save 前等人工确认）。
        entry = data[key]
        if not str(entry.get("supplier_account") or "").strip():
            print("  [info] supplier_account 为空 → 将新建供应商并停在 Save 前", flush=True)
        # R-74：ERP 断库时先等恢复，不然每张都「edit form did not open」白白失败
        if not erp_entry.wait_database():
            print("  [PAUSE] ERP 数据库长时间连不上，整批停止（未录的票可原样重录）", flush=True)
            halted = True
            break
        if not args.skip_cleanup and not cleanup():
            print("  [warn] 清场未完全成功，仍继续", flush=True)
        started = time.time()
        error = ""
        paused = False
        stopped = False
        # 每张票开始前清零「是否已上传」：本票若在 enter() 之前就失败，不能沿用上一张的状态
        # （2026-11-24 实测 8210177363 1 秒就失败，却被当成上传后失败记进不再重录清单）
        getattr(erp_entry, "STAGE", {})["uploaded"] = False
        voucher = ""
        warnings = []
        try:
            # 录入全程锁定英文键盘布局，避免中文输入法拦截按键导致字段写错
            with InputGuard():
                attempt = 0
                previous = ""
                while True:
                    try:
                        result = enter_once(data, key, args)
                        break
                    except PASS_THROUGH:
                        raise
                    except Exception as exc:
                        # R-103（用户 2026-12-06：通宵无人值守，卡顿 / 弹窗不能跳票）：还没上传就失败 = 没占凭证号，
                        # 清场、关挡路弹窗、等卡顿过去，原票从头重录；网络断 / 数据问题 / 已上传照旧往外抛
                        reason = pre_upload_retry_reason(exc, attempt, previous)
                        if reason:
                            print(f"  [retry] {key} 不重试：{reason}", flush=True)
                            raise
                        previous = str(exc)
                        wait = PRE_UPLOAD_RETRY_WAITS[attempt]
                        attempt += 1
                        print(f"  [retry] {key} 上传前失败（{type(exc).__name__}: {str(exc)[:90]}）：没占凭证号，"
                              f"清场、关弹窗、等 {wait}s 后原票重录（第 {attempt}/{len(PRE_UPLOAD_RETRY_WAITS)} 次）",
                              flush=True)
                        snapshot(key, f"重录前：{exc}")
                        recover_for_retry(wait)
            if isinstance(result, dict):
                voucher = result.get("voucher_no") or ""
                if not voucher and args.fill_voucher:
                    # R-126：补空白凭证时凭证号是事先指定、开单时核对过的；打开已有凭证后表单里读凭证号常读空
                    # （2026-12-08 实测 020370 保存完成但「凭证号未读到」，台账登记成空号、文件没改名）
                    voucher = args.fill_voucher.strip().upper()
                    result["voucher_no"] = voucher
                # 本票已录但有需人工补的问题（如新供应商没写回台账，A1）：
                # 不改 ok（改成失败会被下批重录），单独记 warnings 并醒目打印
                warnings = list(result.get("warnings") or [])
                for text in warnings:
                    print(f"  [error] {text}", flush=True)
                if result.get("form_closed") is False:
                    error = "SAVE_UNCERTAIN: 保存后表单未关闭"
                    paused = True
                    print("  [PAUSE] 保存结果不确定，已停止后续票，请人工核对 Register", flush=True)
                elif not result.get("dry_run"):
                    # 凭证号读不到也要登记：查重靠「票号 + 供应商 VAT」，缺凭证号不影响查重。
                    # 2026-11-20 实测 CS-ASB-2026-28 保存成功但没读到凭证号，
                    # 旧逻辑 `and voucher` 直接跳过登记 → 下次会重复录。
                    try:
                        from quickdice.erp import ledger as _ledger
                        _ledger.record_entered(
                            invoice_no=key,
                            voucher_no=voucher,
                            # 原来取的是 data（全部票的字典）而不是本票 entry，
                            # VAT/日期/金额/PDF 全部登记成空 → 查重只能到「疑似」（2026-11-22 修）
                            supplier_vat=str(entry.get("supplier_vat") or ""),
                            supplier_name=str(entry.get("supplier_name") or ""),
                            invoice_date=str(entry.get("invoice_date") or ""),
                            total=str(entry.get("invoice_total") or ""),
                            batch_month=str(entry.get("voucher_date") or "")[:7],
                            source_pdf=str(entry.get("source_pdf") or ""),
                            company=_company_name,
                        )
                        print(f"  [ledger] 已登记 {key} -> {voucher}", flush=True)
                    except Exception as exc:
                        print(f"  [ledger] 登记失败（不影响本票）：{exc}", flush=True)
        except erp_entry.SkipInvoice as exc:
            # 单票救不回来：跳过继续下一张，不阻塞整批。预分配号已被消耗。
            error = f"SKIP: {exc}"
            voucher = exc.voucher_no
            print(f"  [SKIP] {exc}", flush=True)
            print(f"  已消耗凭证号 {voucher or '(未读到)'}，ERP 不会自动取消；下一票会拿新号", flush=True)
        except erp_entry.NeedsHumanReview as exc:
            error = f"PAUSED: {exc}"
            paused = True
            print(f"  [PAUSE] {exc}", flush=True)
        except erp_entry.StagingResidue as exc:
            # 暂存表有残留：程序清不空，后面每张粘贴都会把残留一起带进凭证（2026-11-24 INV-003884 → 020016 多出十几行）。
            # 无人值守也不能跳过继续，整批停下；本票未粘贴未上传，可原样重录，不进不再重录清单
            error = f"STAGING_RESIDUE: {exc}"
            print(f"  [PAUSE] {exc}", flush=True)
            results.append({"invoice": key, "seconds": round(time.time() - started, 1), "ok": False,
                            "error": error, "voucher_no": "", "skipped": False,
                            "warnings": [f"截图/原因：{exc}"],
                            "supplier": (entry.get("supplier_name") or "").strip(),
                            "supplier_status": entry.get("supplier_status") or "", "total": "", "currency": ""})
            save_batch_record(results, RUN_ID)
            if not args.skip_cleanup and not cleanup():
                print("  [warn] 清场未完全成功，请人工检查 ERP", flush=True)
            print("  已暂停：请在 ERP 的 Inventory 暂存表里处理残留明细后，再重新运行剩余票", flush=True)
            halted = True
            break
        except erp_entry.keys.StopRequested as exc:
            # R-107：用户点了停止，本票还没上传（没占凭证号）→ 放弃本单，清场后整批停下；这张下次原样重录
            error = f"STOPPED: {exc}"
            stopped = True
            _STOP["acked"] = True                 # 之后的清场要能动键鼠
            print(f"  [停止] {exc}，清场后停下（这张没占凭证号，下次原样重录）", flush=True)
        except erp_entry.HumanTakeover as exc:
            # 2026-11-22 实测：人工接管后页面不对，原来被当普通失败记 FAIL 并直接录下一张，
            # 2026/33077 一步没录就被跳过、界面显示到了第 4 张。接管 = 有人在场，整批暂停，
            # 这张票不算完成（不登记），下次从它开始。
            error = f"PAUSED: {exc}"
            paused = True
            print(f"  [PAUSE] 人工接管，整批暂停，本票未录：{exc}", flush=True)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            print(f"  !!! {key} 失败：{error}", flush=True)
            # R-74：上传前因断库失败 → 排到队尾，等数据库恢复后再录一次（不占凭证号）
            if (not getattr(erp_entry, "STAGE", {}).get("uploaded") and key not in db_retried
                    and erp_entry.database_down()):
                db_retried.add(key)
                picks.append(key)
                print(f"  [retry] ERP 连不上数据库，{key} 排到队尾，恢复后重录", flush=True)
        if error and not error.startswith(("DUPLICATE", "NEEDS_REVIEW")):
            shot = snapshot(key, error)
            if shot:
                warnings = list(warnings) + [f"出问题时的截图：{shot}"]
            # 只有点过上传之后才失败的票才记「今晚不再重录」（凭证号已被占用，重录会重复）；上传前失败的可以重录
            if unattended() and (paused or getattr(erp_entry, "STAGE", {}).get("uploaded")):
                remember_unattended_skip(key)
            if unattended():
                if paused:
                    # 无人值守：本来要整批停下等人的情况，改为跳过这张、继续录下一张（截图已留）
                    print(f"  [unattended] 无人值守：{key} 跳过，继续下一张（原因：{error[:80]}）", flush=True)
                    error = "SKIP_UNATTENDED: " + error
                    paused = False
        # 本票中途抛错时 enter() 走不到 finish()，台账失败的提醒要从模块里直接取，不能丢
        if not warnings:
            warnings = list(getattr(erp_entry, "_TICKET_WARNINGS", []) or [])
        elapsed = time.time() - started
        preflight = entrydata.preflight_for(key) or {}
        results.append({
            "invoice": key,
            "seconds": round(elapsed, 1),
            "ok": not error,
            "error": error,
            "voucher_no": voucher,
            "skipped": error.startswith("SKIP:"),
            "warnings": warnings,
            # 对账单 CSV 要用的三列，跑批时一并落盘，抽屉不必再反查
            "supplier": (entry.get("supplier_name") or "").strip(),
            "supplier_status": entry.get("supplier_status") or "",
            # 新流程没有预检文件（preflight 恒为空），票面总额取录入数据本身
            "total": str(entry.get("invoice_total") or preflight.get("invoice_total") or ""),
            "currency": str(preflight.get("currency") or ""),
        })
        print(f"  --- {key}: {elapsed:.1f}s {'OK' if not error else 'FAIL'}"
              f"{('  ' + voucher) if voucher else ''}", flush=True)
        save_batch_record(results, RUN_ID)        # 每张票录完就落盘，中途终止也不丢（N20）
        if error and not args.skip_cleanup:
            # 失败现场必须清干净：残留表单/Document Viewer/Success 弹窗会毒化下一张票
            if not cleanup():
                print("  [warn] 失败后清场未完全成功，请人工检查 ERP", flush=True)
        if stopped:
            print("  已停止：剩下的票没有录，下次原样重录", flush=True)
            halted = True
            break
        if paused:
            print("  已暂停：请核对后手动保存，再重新运行剩余票", flush=True)
            halted = True
            break
        # 连续开不了单（2026-12-05 实测：ERP 闲置后弹「Close the application?」挡住 Add New，
        # 88 张每张等 90 秒「edit form did not open」空转失败）：
        # 连续 3 张 → 强制清挡路弹窗、等 1 分钟再试；连续 5 张 → 整批停下，不再空转。
        # 这类失败发生在开单前，没占凭证号，剩下的票可原样重录
        if error and ("edit form did not open" in error or "register window missing" in error
                      or "Add New 点不到" in error):
            open_fails += 1
            if open_fails >= 5:
                print(f"  [PAUSE] 连续 {open_fails} 张打不开编辑表单，ERP 可能断连或被弹窗挡住，整批停下"
                      f"（这些票没占凭证号，处理好 ERP 后可原样重录）", flush=True)
                halted = True
                break
            if open_fails >= 3:
                print(f"  [retry] 连续 {open_fails} 张打不开编辑表单：清挡路弹窗，等 60 秒再录下一张", flush=True)
                try:
                    erp_entry.dismiss_close_app_confirm("连续开单失败", force=True)
                    erp_entry.clear_blockers("连续开单失败")
                except Exception as exc:
                    print(f"  [warn] 清挡路弹窗失败：{type(exc).__name__}: {exc}", flush=True)
                time.sleep(60)
        else:
            open_fails = 0

    ok_count = sum(1 for row in results if row["ok"])
    total = sum(row["seconds"] for row in results)
    print("\n===== 汇总 =====", flush=True)
    for row in results:
        flag = "OK  " if row["ok"] else "FAIL"
        print(f"  {flag} {row['invoice']:24} {row['seconds']:7.1f}s  {row['error'][:70]}", flush=True)
        for text in row.get("warnings") or []:
            print(f"       [error] {text[:120]}", flush=True)
    print(f"  共 {len(results)} 张，成功 {ok_count}，总耗时 {total / 60:.1f} 分钟，"
          f"平均 {total / max(len(results), 1):.1f}s/张", flush=True)

    # 长票（≥20 页）在识别阶段就被跳过，这里点名交给人工，避免用户以为漏跑
    long_file = EXTRACTION_DIR / "skipped-long.json"
    if long_file.is_file():
        try:
            long_list = json.loads(long_file.read_text(encoding="utf-8"))
        except Exception:
            long_list = []
        if long_list:
            print("\n===== 需人工处理（页数过多，自动流程已跳过） =====", flush=True)
            for row in long_list:
                print(f"  {row.get('pages')} 页  {row.get('path')}", flush=True)
            print("  这些票请在 ERP 里手工录入，或拆分成小文件后再跑。", flush=True)

    target = save_batch_record(results, RUN_ID, completed=not halted)
    print(f"  记录：{target}", flush=True)
    return 0 if ok_count == len(results) else 1


RUN_ID = time.strftime("%Y%m%d-%H%M%S")


def save_batch_record(results: list[dict], run_id: str, completed: bool = False) -> Path:
    """写跑批记录：最新一批 BATCH-RUN.json + 本批归档 batches/BATCH-RUN-<run_id>.json。

    N20（2026-11-22 实测）：原来只在整批正常结束时写一次，中途终止 / 暂停后结束，整批记录全丢——
    今晚成功的 019893 / 019895 / 019896 都不在记录里，「批次历史」「对账单」看不到。现在每录完一张就写。
    N21：原来每批整体覆盖 BATCH-RUN.json，「批次历史」实际只有最后一批；现在每批另存归档。
    E 盘 exFAT 不能直接覆盖已存在文件（R-36），统一走 atomic_write_text。
    """
    from quickdice.paths import atomic_write_text
    ok_count = sum(1 for row in results if row.get("ok"))
    payload = json.dumps(
        {
            "run_id": run_id,
            # R-97：整批正常跑到最后一张才为 True（每张录完的中途落盘、中途停下都是 False）
            "completed": completed,
            "results": results,
            "summary": {"count": len(results), "ok": ok_count,
                        "total_seconds": round(sum(row.get("seconds", 0) for row in results), 1)},
        },
        ensure_ascii=False,
        indent=2,
    )
    archive = OUTPUT_DIR / "batches" / f"BATCH-RUN-{run_id}.json"
    if not atomic_write_text(archive, payload):
        print(f"  [error] 跑批归档写入失败：{archive}", flush=True)
    if not atomic_write_text(OUT, payload):
        print(f"  [error] 跑批记录写入失败：{OUT}（归档仍在 {archive}）", flush=True)
        return archive
    return OUT


if __name__ == "__main__":
    raise SystemExit(main())

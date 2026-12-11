"""补齐剩余未识别发票：用指定 Gemini 模型跑 restrict_sha 子集。

为什么需要这个脚本：GUI 的「AI 识别」走 choose_model，只会选 model-center 里
测试全通过的模型（当时是 gemini-2.5-flash），而该模型免费层 20 请求/天已耗尽
（http 429, per day limit）。换模型重跑时 batch_key 会变，旧批次的成功结果不会
被复用，所以必须只跑失败的那几张，成功的结果由 entrydata.build 递归汇总。

用法：
    python scripts/run_remaining.py gemini-3.5-flash-lite
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from quickdice.batch_manifest import scan  # noqa: E402
from quickdice.fast_batch import choose_model, execute  # noqa: E402
from quickdice.storage import Store  # noqa: E402

from quickdice.paths import DATA_DIR, current_company_id  # noqa: E402
DATA = DATA_DIR
from quickdice.paths import EXTRACTION_DIR  # noqa: E402
OUTPUT = EXTRACTION_DIR
COMPANY = int(current_company_id() or 0)


def output_limit_of(model: str) -> int:
    con = sqlite3.connect(str(DATA / "model-center.sqlite3"))
    try:
        row = con.execute("select raw from models where company=? and id=?",
                          (str(COMPANY), model)).fetchone()
    finally:
        con.close()
    if not row:
        return 8192
    try:
        meta = json.loads(row[0])
    except Exception:
        return 8192
    limit = meta.get("outputTokenLimit")
    return limit if isinstance(limit, int) and limit > 0 else 8192


def main() -> int:
    """参数：可选模型名、可选只跑前 N 张。

    模型不传就用配置页"应用"的那个（choose_model：default_models 优先，
    支持 gemini / deepseek 两个平台）。
    """
    forced_model = sys.argv[1] if len(sys.argv) > 1 else ""
    limit = int(sys.argv[2]) if len(sys.argv) > 2 else 0
    store = Store(DATA / "quickdice.sqlite3")
    config = store.config(COMPANY)
    manifest = scan(config.invoice_root)
    print(f"scan: {manifest['pdf_count']} 张 PDF, complete={manifest['complete']}")

    # 已完成集合跨批次累计：换模型会生成新的 batch_key 目录，只看最新一个
    # latest.json 会把"上一个批次已经识别成功的票"当成待办重复跑。
    done: set[str] = set()
    for journal in OUTPUT.glob("company-*/phase2ba3-ai/*/batch.json"):
        try:
            state = json.loads(journal.read_text(encoding="utf8"))
        except (OSError, json.JSONDecodeError):
            continue
        for record in state.get("files", {}).values():
            if record.get("status") in ("extracted", "draft_not_importable"):
                done.add(str(Path(record["source"]).resolve()))
    pending = [f for f in manifest["files"] if str(Path(f["source"]).resolve()) not in done]
    if limit:
        pending = pending[:limit]
    print(f"已完成 {len(done)} 张，本次待处理 {len(pending)} 张：")
    for f in pending:
        print("  -", Path(f["source"]).name)

    if not pending:
        print("没有需要补的票")
        return 0

    selected = choose_model(DATA, COMPANY)
    if forced_model:
        selected["model"] = forced_model
    print("provider:", selected["provider"], "model:", selected["model"],
          "output_limit:", selected["output_limit"], "caps:", selected["capabilities"])

    def progress(done, total, detail=""):
        print(f"[{done}/{total}] {detail}", flush=True)

    result = execute(store=store, company=COMPANY, config=config, manifest=manifest,
                     selected=selected, authorized=True,
                     actor="AI 会话补齐 429 未识别票（换模型重跑）",
                     restrict_sha=[f["sha256"] for f in pending],
                     progress=progress)
    print("=== result ===")
    for r in result["files"]:
        print(Path(r["source"]).name, "|", r["status"], "|", (r.get("error") or "")[:160])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

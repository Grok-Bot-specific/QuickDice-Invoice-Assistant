"""Headless fast-seven runner used by the pilot."""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

from .batch_manifest import scan
from .fast_batch import ProjectVault, choose_model, execute
from .scanner import PROJECT_ROOT
from .storage import Store


def choose_fallback(data: Path, company: int) -> dict:
    path = Path(data) / "model-center.sqlite3"
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        rows = list(
            db.execute(
                "SELECT id, raw FROM models WHERE company=? AND id LIKE 'gemini-%-flash%'",
                (str(company),),
            )
        )
    candidates = []
    for row in rows:
        raw = json.loads(row["raw"] or "{}")
        limit = raw.get("outputTokenLimit")
        if isinstance(limit, int) and limit > 1024 and "image" not in row["id"] and "tts" not in row["id"]:
            candidates.append((row["id"], limit))
    if not candidates:
        raise ValueError("model-center 中没有可用的 Gemini flash 模型")
    model, limit = sorted(candidates)[-1]
    return dict(profile="gemini", model=model, output_limit=limit,
                capabilities={"native_pdf": True, "image": True})


class DebugVault:
    """临时诊断：打印每次凭据读取的实际参数与结果。"""

    def __init__(self, inner):
        self.inner = inner
        self.data = getattr(inner, "data", None)

    def get(self, company, profile):
        value = self.inner.get(company, profile)
        print(f"[vault] company={company!r} profile={profile!r} -> {bool(value)}", flush=True)
        return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run fast-seven extraction for one company")
    parser.add_argument("--company", type=int, required=True)
    parser.add_argument("--data-dir", type=Path, default=PROJECT_ROOT / "data")
    parser.add_argument("--actor", default="codex")
    parser.add_argument("--limit", type=int, default=0, help="只用前 N 张发票做验证")
    parser.add_argument("--sha", action="append", default=[], help="只发送指定的 PDF SHA-256")
    parser.add_argument("--model", default="", help="指定 Gemini 模型，例如 gemini-2.5-flash")
    args = parser.parse_args(argv)

    store = Store(args.data_dir / "quickdice.sqlite3")
    config = store.config(args.company)
    manifest = scan(config.invoice_root)
    if args.limit:
        # 不能截断 manifest：execute 内部会重新扫描目录并与 manifest 比对 identity，
        # 截断后两边必然不一致，直接报「目录在授权后发生变化」。
        # 改为转成 --sha 白名单，让 manifest 与 fresh 同时被过滤。
        keep = manifest["files"][: args.limit]
        args.sha = [f["sha256"] for f in keep if f.get("sha256")]
        manifest["pdf_count"] = len(keep)
    try:
        selected = choose_model(args.data_dir, args.company)
    except ValueError:
        selected = choose_fallback(args.data_dir, args.company)
    if args.model:
        selected = dict(selected, model=args.model)
    print("model:", json.dumps(selected, ensure_ascii=False), flush=True)
    result = execute(
        store=store, company=args.company, config=config, manifest=manifest,
        selected=selected, authorized=True, actor=args.actor,
        vault=ProjectVault(args.data_dir),
        restrict_sha=args.sha or None,
        progress=lambda done, total: print(f"progress {done}/{total}", flush=True),
    )
    summary = {
        "pdf_count": result.get("pdf_count"),
        "files": [
            {"path": f.get("relative_path"), "status": f.get("status"), "error": f.get("error"),
             "ai_reused": f.get("ai_reused"), "result": f.get("result"),
             "extra": sorted(k for k in f if k not in ("relative_path", "status", "error", "source", "sha256", "pages"))}
            for f in result.get("files") or []
        ],
    }
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


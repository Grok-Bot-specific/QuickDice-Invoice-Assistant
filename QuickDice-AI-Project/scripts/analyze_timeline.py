"""手工录票时间线分析（T25/T26 固化版）。

合并观察器采集的数据，输出：
  1. 弹窗目录（标题 / 正文 / 按钮）
  2. 点击热区（按窗口分组）
  3. 响应耗时（点击 → 新窗口/弹窗）
  4. 批次概览（按 session_start 分段）

用法：
    python scripts/analyze_timeline.py                       # 控制台概览
    python scripts/analyze_timeline.py --report              # 同时写 Markdown 报告
    python scripts/analyze_timeline.py --src <jsonl> --out <md>
"""
from __future__ import annotations

import argparse
import collections
import json
from datetime import datetime
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SRC = _ROOT / "data" / "timeline-manual.jsonl"
REPORT_DIR = _ROOT / "output" / "reports"


def load(path: Path) -> list[dict]:
    if not path.is_file():
        raise SystemExit(f"没有采集数据：{path}\n先运行 scripts/watch-erp.cmd 手工录一张票。")
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def segments(rows: list[dict]) -> list[list[dict]]:
    """按 session_start 切分，避免多次启动的数据混在一起。"""
    out: list[list[dict]] = []
    current: list[dict] | None = None
    for row in rows:
        if row.get("kind") == "session_start":
            current = [row]
            out.append(current)
        elif current is None:
            current = [row]
            out.append(current)
        else:
            current.append(row)
    return out


def dialog_catalog(rows: list[dict]) -> list[dict]:
    seen: dict[tuple, dict] = {}
    for row in rows:
        if row.get("kind") != "dialog":
            continue
        texts = row.get("texts") or []
        key = ((row.get("title") or "").strip(), (texts[0] if texts else "").strip()[:80])
        item = seen.setdefault(key, {"title": key[0], "text": key[1],
                                    "buttons": row.get("buttons") or [], "count": 0})
        item["count"] += 1
    return sorted(seen.values(), key=lambda kv: -kv["count"])


def click_zones(rows: list[dict], limit: int = 6) -> dict[str, list[tuple[int, int, int]]]:
    by_window: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for row in rows:
        if row.get("kind") != "click":
            continue
        title = (row.get("title") or "(无标题)")[:40]
        by_window[title][(row.get("x", 0) // 40 * 40, row.get("y", 0) // 20 * 20)] += 1
    return {title: [(x, y, n) for (x, y), n in counter.most_common(limit)]
            for title, counter in sorted(by_window.items(), key=lambda kv: -sum(kv[1].values()))[:6]}


def timings(rows: list[dict], limit: int = 10) -> dict:
    marks = [r for r in rows if r.get("kind") in ("focus", "dialog")]
    gaps: list[tuple[str, float]] = []
    for prev, cur in zip(marks, marks[1:]):
        try:
            t0 = datetime.fromisoformat(prev["at"])
            t1 = datetime.fromisoformat(cur["at"])
        except (KeyError, ValueError):
            continue
        gap = (t1 - t0).total_seconds()
        if 0 <= gap <= 300:
            gaps.append(((cur.get("title") or "(无标题)")[:40], gap))
    ordered = sorted(gaps, key=lambda kv: -kv[1])[:limit]
    values = sorted(g for _, g in gaps)
    stats = {}
    if values:
        stats = {"样本": len(values), "中位": round(values[len(values) // 2], 1),
                 "p90": round(values[int(len(values) * 0.9)], 1), "最大": round(values[-1], 1)}
    return {"slowest": ordered, "stats": stats}


def session_summary(rows: list[dict]) -> list[dict]:
    out = []
    for part in segments(rows):
        clicks = sum(1 for r in part if r.get("kind") == "click")
        dialogs = sum(1 for r in part if r.get("kind") == "dialog")
        end = next((r for r in reversed(part) if r.get("kind") == "session_end"), None)
        out.append({"start": part[0].get("at", "")[:19], "clicks": clicks, "dialogs": dialogs,
                    "seconds": (end or {}).get("seconds"), "version": (end or {}).get("version", "")})
    return out


def render_markdown(rows: list[dict], source: Path) -> str:
    catalog = dialog_catalog(rows)
    zones = click_zones(rows)
    time_info = timings(rows)
    sessions = session_summary(rows)
    lines = [f"# 录票时间线分析 · {datetime.now():%Y-%m-%d %H:%M}", "",
             f"数据源：`{source}` · 记录 {len(rows)} 条 · 会话 {len(sessions)} 段", ""]
    lines += ["## 会话", "", "| 开始 | 点击 | 弹窗 | 时长(s) | 版本 |", "|---|---|---|---|---|"]
    for s in sessions:
        lines.append(f"| {s['start']} | {s['clicks']} | {s['dialogs']} | {s['seconds'] or '-'} | {s['version'] or '-'} |")
    lines += ["", "## 弹窗目录", "", "| 次数 | 标题 | 正文 | 按钮 |", "|---|---|---|---|"]
    for d in catalog:
        lines.append(f"| {d['count']} | {d['title'][:40]} | {d['text'][:60]} | {'/'.join(d['buttons'])[:40]} |")
    lines += ["", "## 点击热区", ""]
    for title, zones_list in zones.items():
        lines.append(f"### {title}")
        lines += ["| x | y | 次数 |", "|---|---|---|"]
        lines += [f"| {x} | {y} | {n} |" for x, y, n in zones_list]
        lines.append("")
    lines += ["## 响应耗时", ""]
    if time_info["stats"]:
        s = time_info["stats"]
        lines.append(f"样本 {s['样本']}，中位 {s['中位']}s，p90 {s['p90']}s，最大 {s['最大']}s")
    lines += ["", "| 耗时(s) | 目标窗口 |", "|---|---|"]
    lines += [f"| {g:.1f} | {label} |" for label, g in time_info["slowest"]]
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="录票时间线分析")
    parser.add_argument("--src", default=str(DEFAULT_SRC))
    parser.add_argument("--out")
    parser.add_argument("--report", action="store_true", help="写 Markdown 报告到 reports 目录")
    args = parser.parse_args(argv)

    source = Path(args.src)
    rows = load(source)
    catalog = dialog_catalog(rows)
    zones = click_zones(rows)
    time_info = timings(rows)
    sessions = session_summary(rows)

    print(f"记录 {len(rows)} 条 · 会话 {len(sessions)} 段")
    for s in sessions:
        print(f"  {s['start']}  点击 {s['clicks']}  弹窗 {s['dialogs']}  时长 {s['seconds'] or '-'}s")
    print(f"\n弹窗 {len(catalog)} 种：")
    for d in catalog[:8]:
        print(f"  ×{d['count']}  {d['title'][:40]:40} {d['text'][:40]}")
    if time_info["stats"]:
        s = time_info["stats"]
        print(f"\n耗时：样本 {s['样本']}  中位 {s['中位']}s  p90 {s['p90']}s  最大 {s['最大']}s")
    print("\n最慢切换：")
    for label, gap in time_info["slowest"][:5]:
        print(f"  {gap:6.1f}s  → {label}")

    if args.report or args.out:
        report_dir = REPORT_DIR if args.report else Path(args.out).parent
        report_dir.mkdir(parents=True, exist_ok=True)
        target = Path(args.out) if args.out else report_dir / f"timeline-{datetime.now():%Y%m%d-%H%M}.md"
        target.write_text(render_markdown(rows, source), encoding="utf-8")
        print(f"\n报告已写入：{target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

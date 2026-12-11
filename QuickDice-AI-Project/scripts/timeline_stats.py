"""分析 watch_erp.py 采到的手工录票时间线，产出可直接用于改代码的结论。

用法：
    python scripts/timeline_stats.py                 # 概览（弹窗 + 点击 + 页面 + 响应）
    python scripts/timeline_stats.py --dialogs       # 只看弹窗（含存在时长）
    python scripts/timeline_stats.py --clicks        # 只看点击热区
    python scripts/timeline_stats.py --pages         # 只看页面窗口停留时长
    python scripts/timeline_stats.py --latency       # 只看点击→响应耗时
    python scripts/timeline_stats.py --path <目录>    # 分析目录下全部 jsonl（同事回收的数据）

数据来源：<项目>/data/timeline-manual.jsonl（watch-erp.cmd 采集）
         打包版采集器的数据在 <采集器目录>/data/*.jsonl
"""
from __future__ import annotations

import argparse
import collections
import json
import re
import statistics
from datetime import datetime
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "data" / "timeline-manual.jsonl"


def load(path: Path) -> list[dict]:
    """读一个文件或目录下的全部 jsonl。"""
    files = sorted(path.glob("*.jsonl")) if path.is_dir() else [path]
    rows: list[dict] = []
    for item in files:
        if not item.is_file():
            continue
        for line in item.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    if not rows:
        raise SystemExit(f"没有采集数据：{path}\n先跑 scripts/watch-erp.cmd 手工录一张票。")
    return rows


def _norm_title(title: str) -> str:
    """把标题里的单号/流水号抹成 #，让同一页面聚成一组。"""
    text = re.sub(r"[A-Z]{2,4}-\d{4}-\d{3,}", "#", title or "")
    text = re.sub(r"\d+", "#", text)
    text = " ".join(text.split())
    return text[:56] or "(无标题)"


def dialogs(rows: list[dict]) -> None:
    seen: dict[tuple, dict] = {}
    for row in rows:
        if row.get("kind") != "dialog":
            continue
        texts = row.get("texts") or []
        key = (row.get("title", ""), (texts[0] if texts else "")[:60])
        item = seen.setdefault(key, {"count": 0, "buttons": row.get("buttons"), "texts": texts})
        item["count"] += 1

    print(f"唯一弹窗 {len(seen)} 种：\n")
    for (title, first), item in sorted(seen.items(), key=lambda kv: -kv[1]["count"]):
        print(f"×{item['count']}  [{title[:44] or '(无标题)'}]")
        print(f"      正文: {first[:110]}")
        print(f"      按钮: {item['buttons']}")

    by_title: dict[str, list[float]] = collections.defaultdict(list)
    for row in rows:
        if row.get("kind") == "dialog_end":
            by_title[(row.get("title") or "(无标题)")[:40]].append(float(row.get("seconds") or 0))
    if by_title:
        print("\n弹窗存在时长（出现 → 消失，v3 采集）：")
        for title, values in sorted(by_title.items(), key=lambda kv: -sum(kv[1])):
            values.sort()
            print(f"  {title:42s} n={len(values):2d} 中位 {statistics.median(values):6.2f}s "
                  f"最长 {values[-1]:6.2f}s 合计 {sum(values):7.1f}s")


def clicks(rows: list[dict]) -> None:
    data = [r for r in rows if r.get("kind") == "click"]
    print(f"点击 {len(data)} 次，按窗口标题分组：\n")
    by_window = collections.defaultdict(list)
    for row in data:
        title = (row.get("title") or "")[:38]
        by_window[title].append(row)
    for title, items in sorted(by_window.items(), key=lambda kv: -len(kv[1]))[:6]:
        print(f"{len(items):3d} 次  {title}")
        hot = collections.Counter(((i["x"] // 40 * 40, i["y"] // 20 * 20) for i in items))
        for (x, y), n in hot.most_common(6):
            print(f"        x≈{x:<5} y≈{y:<5} {n} 次")
        ys = [i["y"] for i in items]
        print(f"        y 范围 {min(ys)}..{max(ys)}")
        print()


def pages(rows: list[dict]) -> None:
    """每个页面窗口的停留时长。v3 用 focus_end；v2 数据用相邻 focus 时间差推算。"""
    exact = [r for r in rows if r.get("kind") == "focus_end"]
    groups: dict[str, list[float]] = collections.defaultdict(list)
    estimated = False

    if exact:
        for row in exact:
            groups[_norm_title(row.get("title") or "")].append(float(row.get("seconds") or 0))
    else:
        estimated = True
        marks = [r for r in rows if r.get("kind") == "focus"]
        for prev, cur in zip(marks, marks[1:]):
            try:
                gap = (datetime.fromisoformat(cur["at"]) - datetime.fromisoformat(prev["at"])).total_seconds()
            except (KeyError, ValueError):
                continue
            if 0 <= gap <= 1800:
                groups[_norm_title(prev.get("title") or "")].append(gap)

    total = sum(sum(v) for v in groups.values())
    hint = "（无 focus_end，按窗口切换间隔推算）" if estimated else ""
    print(f"页面停留{hint}：")
    print(f"  共 {sum(len(v) for v in groups.values())} 段，累计 {total/60:.1f} 分钟\n")
    for title, values in sorted(groups.items(), key=lambda kv: -sum(kv[1]))[:15]:
        values.sort()
        print(f"  {len(values):3d} 次 | 中位 {statistics.median(values):5.1f}s | "
              f"最长 {values[-1]:6.1f}s | 合计 {sum(values)/60:5.1f}m | {title}")


def latency(rows: list[dict]) -> None:
    """点击 → 下一次窗口切换的间隔。这才是 ERP 真实响应耗时（校准超时用）。"""
    marks = [r for r in rows if r.get("kind") in ("click", "focus", "dialog")]
    pairs: list[tuple[str, float]] = []
    last_click: dict | None = None
    for row in marks:
        if row.get("kind") == "click":
            last_click = row
            continue
        if last_click is None:
            continue
        try:
            gap = (datetime.fromisoformat(row["at"]) - datetime.fromisoformat(last_click["at"])).total_seconds()
        except (KeyError, ValueError):
            last_click = None
            continue
        if 0.05 <= gap <= 120:
            pairs.append((_norm_title(row.get("title") or ""), gap))
        last_click = None

    if not pairs:
        print("响应耗时：没有「点击 → 新窗口」配对（v2 数据只有少量点击）。")
        return
    values = sorted(g for _, g in pairs)
    print(f"点击 → 响应（{len(values)} 对）：")
    for title, seconds in sorted(pairs, key=lambda kv: -kv[1])[:10]:
        print(f"  {seconds:6.2f}s  → {title}")
    print(f"\n  中位 {statistics.median(values):.2f}s，"
          f"p90 {values[int(len(values) * 0.9)]:.2f}s，最大 {values[-1]:.2f}s")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="手工录票时间线分析")
    parser.add_argument("--path", default=str(SRC), help="jsonl 文件或所在目录")
    parser.add_argument("--dialogs", action="store_true")
    parser.add_argument("--clicks", action="store_true")
    parser.add_argument("--pages", action="store_true")
    parser.add_argument("--latency", "--timing", dest="latency", action="store_true")
    args = parser.parse_args(argv)
    rows = load(Path(args.path))
    if not any((args.dialogs, args.clicks, args.pages, args.latency)):
        args.dialogs = args.clicks = args.pages = args.latency = True
    if args.dialogs:
        dialogs(rows)
        print()
    if args.clicks:
        clicks(rows)
    if args.pages:
        pages(rows)
        print()
    if args.latency:
        latency(rows)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

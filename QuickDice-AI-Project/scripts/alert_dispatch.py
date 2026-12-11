"""告警投递：把 data/alerts/pending.jsonl 里的条目发到远程。

设计背景（用户 2026-11-20）：
全自动流程出错时使用者可能不在电脑前，本地声音 + 托盘通知覆盖不到，
所以需要远程。应用侧只负责把告警写进 JSONL 队列（ui/alerts.py），
本脚本负责投递，两者解耦让应用不必持有任何凭据、也不必联网。

支持的通道（配置文件 data/alerts/config.json，缺省即跳过该通道）：
  smtp      —— 普通邮件，任何邮箱都能用
  webhook   —— 通用 POST JSON，企业微信 / 钉钉 / Server酱 / Telegram Bot 都走这个
  agent_mail—— 预留；Agent Mail 连接器当前状态为未开通（not_bound），
               开通后可由外部 Agent 读取队列投递，本脚本不直接调 MCP。

用法：
    python scripts/alert_dispatch.py              # 投递并归档已发送条目
    python scripts/alert_dispatch.py --dry-run    # 只打印要发什么，不真发
    python scripts/alert_dispatch.py --test       # 发一条测试告警，验证通道配置

配置示例（data/alerts/config.json）：
{
  "smtp": {"host": "smtp.qq.com", "port": 465, "ssl": true,
           "user": "me@qq.com", "password": "授权码", "to": ["me@qq.com"]},
  "webhook": {"url": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xxx",
              "body_key": "text", "body_template": "content"}
}
"""
from __future__ import annotations

import argparse
import json
import smtplib
import ssl
import sys
import urllib.request
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
QUEUE = DATA / "alerts" / "pending.jsonl"
CONFIG = DATA / "alerts" / "config.json"
SENT = DATA / "alerts" / "sent.jsonl"


def load_config() -> dict:
    if not CONFIG.is_file():
        return {}
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"[warn] 配置读取失败：{exc}")
        return {}


def load_queue() -> list[dict]:
    if not QUEUE.is_file():
        return []
    items = []
    for line in QUEUE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            items.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return items


def render(items: list[dict]) -> tuple[str, str]:
    """把队列渲染成邮件主题与正文。"""
    urgent = [i for i in items if "人工介入" in str(i.get("level"))]
    subject = f"[QuickDice] {len(items)} 条告警" + (f"，{len(urgent)} 条需人工介入" if urgent else "")
    lines = [f"采集时间：{datetime.now():%Y-%m-%d %H:%M}", ""]
    for item in items:
        lines.append(f"· [{item.get('level')}] {item.get('title')}")
        if item.get("detail"):
            lines.append(f"    {item['detail']}")
        if item.get("waited_minutes"):
            lines.append(f"    已等待 {item['waited_minutes']} 分钟，出现 {item.get('count')} 次")
        lines.append("")
    lines.append("—— QuickDice 录票助手自动告警")
    return subject, "\n".join(lines)


def send_smtp(cfg: dict, subject: str, body: str) -> bool:
    host = cfg.get("host")
    to = cfg.get("to") or []
    if not host or not to:
        print("[skip] smtp 未配置完整（host / to）")
        return False
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = cfg.get("user") or host
    msg["To"] = ", ".join(to)
    msg.set_content(body)
    port = int(cfg.get("port") or 465)
    try:
        if cfg.get("ssl", True):
            with smtplib.SMTP_SSL(host, port, context=ssl.create_default_context(), timeout=20) as s:
                if cfg.get("user"):
                    s.login(cfg["user"], cfg["password"])
                s.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=20) as s:
                s.starttls(context=ssl.create_default_context())
                if cfg.get("user"):
                    s.login(cfg["user"], cfg["password"])
                s.send_message(msg)
        print(f"[ok] smtp 已发送 -> {', '.join(to)}")
        return True
    except Exception as exc:
        print(f"[fail] smtp: {type(exc).__name__}: {exc}")
        return False


def send_webhook(cfg: dict, subject: str, body: str) -> bool:
    url = cfg.get("url")
    if not url:
        print("[skip] webhook 未配置 url")
        return False
    # 企业微信/钉钉要 {"msgtype":"text","text":{"content":"..."}}；Server酱要 {"title","desp"}
    payload = {"msgtype": "text", "text": {"content": f"{subject}\n\n{body}"}}
    if cfg.get("body_template") == "serverchan":
        payload = {"title": subject, "desp": body}
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            ok = 200 <= resp.status < 300
        print(f"[{'ok' if ok else 'fail'}] webhook -> HTTP {resp.status}")
        return ok
    except Exception as exc:
        print(f"[fail] webhook: {type(exc).__name__}: {exc}")
        return False


def archive(items: list[dict]) -> None:
    """投递成功后归档，并清空队列。E 盘不能覆盖写，走低层追加 + unlink 重建。"""
    if not items:
        return
    try:
        SENT.parent.mkdir(parents=True, exist_ok=True)
        import os
        fd = os.open(str(SENT), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o666)
        try:
            for item in items:
                item = dict(item, sent=datetime.now().strftime("%Y-%m-%dT%H:%M:%S"))
                os.write(fd, (json.dumps(item, ensure_ascii=False) + "\n").encode("utf-8"))
        finally:
            os.close(fd)
        QUEUE.unlink(missing_ok=True)
        print(f"[ok] 已归档 {len(items)} 条到 sent.jsonl，队列已清空")
    except OSError as exc:
        print(f"[warn] 归档失败：{exc}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="投递 QuickDice 告警队列")
    ap.add_argument("--dry-run", action="store_true", help="只打印，不真正发送")
    ap.add_argument("--test", action="store_true", help="发一条测试告警")
    ap.add_argument("--keep", action="store_true", help="发送后不清空队列")
    args = ap.parse_args(argv)

    items = load_queue()
    if args.test:
        items = [{
            "created": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            "level": "需要人工介入",
            "title": "通道测试（非真实告警）",
            "detail": "如果你收到这条，说明告警投递链路已通。",
            "count": 1, "waited_minutes": 0,
        }]
        print("发送测试告警")
    if not items:
        print("队列为空，无需投递")
        return 0

    subject, body = render(items)
    if args.dry_run:
        print("=== DRY RUN ===")
        print("主题:", subject)
        print(body)
        return 0

    cfg = load_config()
    if not cfg:
        print(f"没有配置文件 {CONFIG}，只打印不发送：")
        print("主题:", subject)
        print(body)
        print("\n下一步：按脚本头部注释填 data/alerts/config.json")
        return 2

    sent = False
    if "smtp" in cfg:
        sent = send_smtp(cfg["smtp"], subject, body) or sent
    if "webhook" in cfg:
        sent = send_webhook(cfg["webhook"], subject, body) or sent
    if not sent:
        print("没有可用通道成功投递，队列保留")
        return 1
    if not args.keep and not args.test:
        archive(items)
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""把 .claude/hookify.*.local.md 规则的提醒送进 Claude 的上下文（PreToolUse additionalContext）。

为什么要有它（2026-11-22 实测 + 官方 hooks 文档）：
  · hookify 的 warn 只输出 systemMessage，文档写明 systemMessage 是"shown to the user"，
    Claude 收不到 —— 规则管不住 AI；
  · hookify 用系统默认编码（这台机器是 GBK）读规则，含中文的规则会被静默丢弃；
  · hookify 的 hook 走 `python3` 别名 + shell，偶发 "can't open file ...python3.exe"。
本脚本：规则仍只写在 hookify 文件里（单一来源），按 UTF-8 读，只做提醒、永不拦截，
任何异常都静默放行（exit 0），绝不因为自己出错而卡住工具调用。只用标准库。
"""
import glob
import json
import os
import re
import sys


def parse(text):
    """解析 hookify 规则 frontmatter（与 hookify 的简易格式一致）。返回 (meta, conditions, body)。"""
    if not text.startswith("---"):
        return None
    parts = text.split("---", 2)
    if len(parts) < 3:
        return None
    meta, conds, cur = {}, [], None
    for line in parts[1].splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if not line.startswith((" ", "\t")) and ":" in line and not s.startswith("-"):
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip().strip('"').strip("'")
        elif s.startswith("-") and ":" in s:
            k, v = s[1:].split(":", 1)
            cur = {k.strip(): v.strip().strip('"').strip("'")}
            conds.append(cur)
        elif cur is not None and ":" in s:
            k, v = s.split(":", 1)
            cur[k.strip()] = v.strip().strip('"').strip("'")
    return meta, conds, parts[2].strip()


def field(name, tool, tin):
    if name == "file_path":
        return tin.get("file_path", "")
    if tool == "MultiEdit":
        joined = " ".join(e.get("new_string", "") for e in tin.get("edits", []))
        return joined if name in ("content", "new_text") else ""
    if name == "content":
        return tin.get("content") or tin.get("new_string", "")
    if name == "new_text":
        return tin.get("new_string", "")
    if name == "old_text":
        return tin.get("old_string", "")
    return ""


def check(cond, tool, tin):
    value, pattern, op = field(cond.get("field", ""), tool, tin) or "", cond.get("pattern", ""), cond.get("operator", "regex_match")
    if op == "regex_match":
        return re.search(pattern, value) is not None
    if op == "contains":
        return pattern in value
    if op == "not_contains":
        return pattern not in value
    if op == "equals":
        return value == pattern
    if op == "starts_with":
        return value.startswith(pattern)
    if op == "ends_with":
        return value.endswith(pattern)
    return False


def main():
    data = json.loads(sys.stdin.buffer.read().decode("utf-8-sig") or "{}")
    tool, tin = data.get("tool_name", ""), data.get("tool_input") or {}
    if tool not in ("Edit", "Write", "MultiEdit"):
        return
    root = os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or os.getcwd()
    hits = []
    for path in sorted(glob.glob(os.path.join(root, ".claude", "hookify.*.local.md"))):
        try:
            parsed = parse(open(path, encoding="utf-8").read())
        except (OSError, UnicodeDecodeError):
            continue
        if not parsed:
            continue
        meta, conds, body = parsed
        if str(meta.get("enabled", "true")).lower() != "true" or meta.get("event", "all") not in ("file", "all"):
            continue
        if conds and all(check(c, tool, tin) for c in conds):
            hits.append(f"[{meta.get('name', os.path.basename(path))}]\n{body}")
    if hits:
        out = {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                      "additionalContext": "\n\n".join(hits)}}
        sys.stdout.write(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)

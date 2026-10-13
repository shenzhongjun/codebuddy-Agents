#!/usr/bin/env bash
# CodeBuddy statusline: 当前目录 | ctx 已用% (剩余%)
input=$(cat)

python3 - "$input" <<'PYEOF'
import json
import os
import sys

RESET = "\033[0m"
BLUE = "\033[01;34m"
GREEN = "\033[01;32m"
YELLOW = "\033[01;33m"
RED = "\033[01;31m"

def color_for(pct):
    if pct < 70:
        return GREEN
    elif pct < 90:
        return YELLOW
    return RED

try:
    data = json.loads(sys.argv[1]) if len(sys.argv) > 1 else json.load(sys.stdin)
except Exception:
    print(f"| ctx --")
    sys.exit(0)

if not isinstance(data, dict):
    print(f"| ctx --")
    sys.exit(0)

cwd = data.get("workspace", {}).get("current_dir") if isinstance(data.get("workspace"), dict) else None
cw = data.get("context_window")

if not isinstance(cw, dict) or cw.get("used_percentage") is None or cw.get("remaining_percentage") is None:
    ctx_part = "ctx --"
else:
    try:
        used = float(cw["used_percentage"])
        remaining = float(cw["remaining_percentage"])
    except (TypeError, ValueError):
        ctx_part = "ctx --"
    else:
        c = color_for(used)
        ctx_part = f"{c}ctx {used:g}% (剩余 {remaining:g}%){RESET}"

path_part = f"{BLUE}{cwd}{RESET}" if cwd else ""

def get_topic(data):
    # 优先用 transcript_path，否则用 session_id + cwd 推导会话记录路径
    path = data.get("transcript_path")
    if not path:
        sid = data.get("session_id")
        c = data.get("cwd") or (data.get("workspace") or {}).get("current_dir") or ""
        if not sid or not c:
            return None
        path = os.path.join(os.path.expanduser("~/.codebuddy/projects"),
                            c.strip("/").replace("/", "-"), sid + ".jsonl")
    try:
        title = None
        with open(path, "r", errors="replace") as f:
            for line in f:
                if '"ai-title"' not in line:
                    continue
                try:
                    d = json.loads(line)
                except Exception:
                    continue
                if d.get("type") == "ai-title" and d.get("aiTitle"):
                    title = d["aiTitle"]  # 取最后一条（可能被更新过）
        return title
    except Exception:
        return None

topic_part = get_topic(data) or "--"

model = data.get("model")
if isinstance(model, dict):
    model = model.get("display_name") or model.get("id")
model_part = model if model else "--"
print(f"{path_part} | {topic_part} | {ctx_part} | {model_part}")
PYEOF

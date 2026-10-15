#!/usr/bin/env bash
# CodeBuddy statusline: /path | 会话主题 | ctx 已用% (剩余 %) | 模型
# 主题回退链: ai-title → 周期总结(优先中文) → 首条用户消息
input=$(cat)

python3 - "$input" <<'PYEOF'
import json
import os
import re
import sys

def main():
    try:
        data = json.loads(sys.argv[1]) if len(sys.argv) > 1 else json.load(sys.stdin)
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}

    ws = data.get("workspace") or {}
    cwd = ws.get("current_dir", "") if isinstance(ws, dict) else ""
    model = data.get("model")
    if isinstance(model, dict):
        model = model.get("display_name") or model.get("id")
    model = model or ""
    cw = data.get("context_window") or {}
    if not isinstance(cw, dict):
        cw = {}
    used, rem = cw.get("used_percentage"), cw.get("remaining_percentage")

    title = ""
    periodic_any = ""
    fallback = ""
    tp = data.get("transcript_path")
    if not tp:
        sid = data.get("session_id")
        c = data.get("cwd") or cwd
        if sid and c:
            tp = os.path.join(os.path.expanduser("~/.codebuddy/projects"),
                              c.strip("/").replace("/", "-"), sid + ".jsonl")
    if tp:
        try:
            with open(tp, encoding="utf-8", errors="replace") as f:
                for ln in f:
                    try:
                        e = json.loads(ln)
                    except Exception:
                        continue
                    t = e.get("type")
                    if t == "ai-title" and e.get("aiTitle"):
                        title = e["aiTitle"]  # 取最后一条（可能被更新过）
                    elif t == "summary":
                        s = (e.get("summary") or "").strip()
                        if not s:
                            continue
                        src = (e.get("providerData") or {}).get("source", "")
                        if src == "periodic":
                            periodic_any = s
                            if re.search(r"[\u4e00-\u9fff]", s):
                                fallback = s
                        elif src == "initial-user-message" and not fallback:
                            fallback = s
        except OSError:
            pass
    title = title or fallback or periodic_any
    if len(title) > 40:
        title = title[:40] + "…"

    BLUE = "\033[01;34m"
    WHITE = "\033[01;37m"
    GREEN = "\033[01;32m"
    YELLOW = "\033[01;33m"
    RED = "\033[01;31m"
    CYAN = "\033[01;36m"
    NC = "\033[00m"

    line = f"{BLUE}{cwd}{NC}"
    if title:
        line += f" {WHITE}| {title}{NC}"
    try:
        u, r = float(used), float(rem)
        c = RED if u >= 90 else (YELLOW if u >= 70 else GREEN)
        line += f" {c}| ctx {u:.2f}% (剩余 {r:.2f}%){NC}"
    except (TypeError, ValueError):
        line += f" {YELLOW}| ctx --{NC}"

    cost_info = data.get("cost") or {}
    if not isinstance(cost_info, dict):
        cost_info = {}
    try:
        usd = float(cost_info.get("total_cost_usd") or 0)
        if usd > 0:
            line += f" | ${usd:.2f}"
    except (TypeError, ValueError):
        pass
    try:
        ms = float(cost_info.get("total_duration_ms") or 0)
        if ms >= 60000:
            line += f" | {int(ms // 60000)}m"
        elif ms > 0:
            line += f" | {int(ms // 1000)}s"
    except (TypeError, ValueError):
        pass

    if model:
        line += f" {CYAN}| {model}{NC}"
    print(line)

main()
PYEOF

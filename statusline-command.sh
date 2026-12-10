#!/usr/bin/env bash
# CodeBuddy status line
# 提示符：[MM-DD HH:MM:SS| 当前目录]
# 附加：会话主题（ai-title → 周期总结 → 首条用户消息）+ ctx 使用率
input=$(cat)

python3 - "$input" <<'PYEOF'
import json
import os
import re
import sys
from datetime import datetime


def main():
    try:
        data = json.loads(sys.argv[1]) if len(sys.argv) > 1 else json.load(sys.stdin)
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}

    # ---- 提示符 ----
    now = datetime.now().strftime("%m-%d %H:%M:%S")
    ws = data.get("workspace") or {}
    cwd = ws.get("current_dir", "") if isinstance(ws, dict) else ""
    cwd = cwd or data.get("cwd") or os.getcwd()

    # ---- 会话主题 ----
    title = ""
    custom_title = ""
    periodic_any = ""
    fallback = ""
    tp = data.get("transcript_path")
    if not tp:
        sid = data.get("session_id")
        c = data.get("cwd") or cwd
        if sid and c:
            tp = os.path.join(
                os.path.expanduser("~/.codebuddy/projects"),
                c.strip("/").replace("/", "-"),
                sid + ".jsonl",
            )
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
                        title = e["aiTitle"]
                    elif t == "custom-title" and (e.get("customTitle") or "").strip():
                        custom_title = e["customTitle"].strip()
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
    title = custom_title or title or fallback or periodic_any
    if len(title) > 40:
        title = title[:40] + "…"

    # ---- ctx 使用率 ----
    cw = data.get("context_window") or {}
    if not isinstance(cw, dict):
        cw = {}
    used, rem = cw.get("used_percentage"), cw.get("remaining_percentage")

    DIM    = "\033[2m"      # 结构字符：中括号、竖线
    TIME   = "\033[38;5;117m"  # 日期时间：亮天蓝（不加粗）
    CYAN   = "\033[38;5;80m"  # 路径：亮青（不加粗）
    WHITE  = "\033[01;37m"  # 主题：加粗白
    GREEN  = "\033[32m"
    YELLOW = "\033[01;33m"
    RED    = "\033[31m"
    RESET  = "\033[0m"

    line = f"{DIM}[{RESET}{TIME}{now}{RESET}{DIM}| {RESET}{CYAN}{cwd}{RESET}{DIM}]{RESET}"
    if title:
        line += f" {DIM}| {RESET}{WHITE}{title}{RESET}"
    try:
        u, r = float(used), float(rem)
        c = RED if u >= 70 else (YELLOW if u >= 50 else GREEN)
        line += f" {DIM}| {RESET}{c}ctx {u:.2f}% (剩余 {r:.2f}%){RESET}"
    except (TypeError, ValueError):
        line += f" {DIM}| {RESET}{YELLOW}ctx --{RESET}"
    print(line)


main()
PYEOF

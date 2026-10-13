#!/bin/bash
# CodeBuddy Code status line
# Format: /path | session title | ctx 4.54% (剩余 95.46%) | GLM-5.3-Flash
# Colors: path blue, title white, ctx green/yellow/red by threshold, model cyan
# Uses python3 for JSON parsing (jq not installed on this system)
python3 -c '
import json, sys

try:
    data = json.load(sys.stdin)
except Exception:
    data = {}

cwd = (data.get("workspace") or {}).get("current_dir", "")
model = (data.get("model") or {}).get("display_name", "")
cw = data.get("context_window") or {}
used = cw.get("used_percentage")
rem = cw.get("remaining_percentage")

# Session title: last "ai-title" entry in the transcript is the AI-generated
# Chinese topic (e.g. "查找实时显示上下文用量的插件"). If transcript_path is
# missing (older versions), reconstruct the path from session_id + cwd.
# Fallback: Chinese periodic summary, then first user message.
import os
import re
title = ""
fallback = ""
periodic_any = ""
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
                if "ai-title" in ln:
                    # AI-generated session topic; keep the last one
                    try:
                        e = json.loads(ln)
                    except Exception:
                        e = None
                    if e and e.get("type") == "ai-title" and e.get("aiTitle"):
                        title = e["aiTitle"]
                        continue
                if "summary" not in ln:
                    continue
                try:
                    e = json.loads(ln)
                except Exception:
                    continue
                if e.get("type") != "summary":
                    continue
                src = (e.get("providerData") or {}).get("source", "")
                s = (e.get("summary") or "").strip()
                if not s:
                    continue
                if src == "periodic":
                    periodic_any = s
                    if re.search(r"[\u4e00-\u9fff]", s):
                        fallback = s
                elif src == "initial-user-message" and not fallback:
                    fallback = s
    except Exception:
        pass
title = title or fallback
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
if used is not None and rem is not None:
    # 阈值提醒：已用 <70% 绿色，70-89% 黄色，>=90% 红色
    if used >= 90:
        ctx_color = RED
    elif used >= 70:
        ctx_color = YELLOW
    else:
        ctx_color = GREEN
    line += f" {ctx_color}| ctx {used:.2f}% (剩余 {rem:.2f}%){NC}"
else:
    line += f" {YELLOW}| ctx --{NC}"
if model:
    line += f" {CYAN}| {model}{NC}"
print(line)
'

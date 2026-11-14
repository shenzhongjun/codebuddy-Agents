#!/usr/bin/env bash
# del-session.sh —— 按会话 id 删除 CodeBuddy Code 会话
# 用法: ./del-session.sh <会话id> [更多id...]
# 回车确认删除；输入任何其它字符或 Ctrl-C 取消。
set -euo pipefail

BASE="$HOME/.codebuddy/projects"

if [ $# -eq 0 ]; then
  echo "用法: $(basename "$0") <会话id> [更多id...]" >&2
  echo "  会话id 形如 01a1d8b6-c62d-7ba1-aee1-1b3e0872d621" >&2
  exit 1
fi

ids=()
for id in "$@"; do
  # 只接受标准 uuid 形态，防止手抖传入通配符误删
  if [[ ! "$id" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]]; then
    echo "[跳过] 非法 id（格式不对）: $id" >&2
    continue
  fi
  if [ -n "${CODEBUDDY_SESSION_ID:-}" ] && [ "$id" = "$CODEBUDDY_SESSION_ID" ]; then
    echo "[跳过] 这是当前正在运行的会话，删了本轮对话会断档: $id" >&2
    continue
  fi
  ids+=("$id")
done

if [ ${#ids[@]} -eq 0 ]; then
  echo "没有可处理的 id，退出。" >&2
  exit 1
fi

targets=()
for id in "${ids[@]}"; do
  # 精确匹配 <id>.jsonl、<id> 目录、<id>-xxx 附属文件；不做前缀模糊匹配
  while IFS= read -r p; do
    targets+=("$p")
  done < <(find "$BASE" -maxdepth 2 \( -name "${id}.jsonl" -o -name "$id" -o -name "${id}-*" \) 2>/dev/null | sort)
done

if [ ${#targets[@]} -eq 0 ]; then
  echo "未找到任何匹配项（可能已经删过了）。"
  exit 0
fi

echo "将删除以下 ${#targets[@]} 项:"
for p in "${targets[@]}"; do
  if [ -d "$p" ]; then
    printf '  [目录] %-90s %s\n' "${p#$HOME/}" "$(du -sh "$p" 2>/dev/null | cut -f1)"
  else
    printf '  [文件] %-90s %s\n' "${p#$HOME/}" "$(du -h "$p" 2>/dev/null | cut -f1)"
  fi
done

echo
read -r -p "回车确认删除，输入其它任何内容取消: " ans
if [ -n "$ans" ]; then
  echo "已取消，什么都没删。"
  exit 0
fi

for p in "${targets[@]}"; do
  rm -rf -- "$p"
  echo "已删除: ${p#$HOME/}"
done

echo "完成，列表里不会再出现这些会话。"

#!/bin/bash
# SessionStart hook：仅在以 --agent bioinfo-* 启动的会话里，把对应角色手册与协作协议注入上下文。
# 判别依据：父进程链上 codebuddy 进程的 argv（SessionStart 入参与环境变量均不含 agent 名）。
set -u

agent=""
pid="${PPID:-}"
depth=0
while [ "$depth" -lt 8 ] && [ -n "$pid" ] && [ "$pid" != "0" ] && [ -r "/proc/$pid/cmdline" ]; do
  mapfile -d '' -t argv < "/proc/$pid/cmdline" 2>/dev/null
  if [ "${#argv[@]}" -gt 0 ] && [ "$(basename -- "${argv[0]}")" = "codebuddy" ]; then
    for ((i = 0; i < ${#argv[@]}; i++)); do
      case "${argv[$i]}" in
        --agent)
          agent="${argv[$((i + 1))]:-}"
          break 2
          ;;
        --agent=*)
          agent="${argv[$i]#--agent=}"
          break 2
          ;;
      esac
    done
    break
  fi
  pid=$(awk '/^PPid:/{print $2}' "/proc/$pid/status" 2>/dev/null)
  depth=$((depth + 1))
done

case "$agent" in
  bioinfo-*) ;;
  *) exit 0 ;;
esac

for f in \
  "/home/zhouyj/.codebuddy/skills/$agent/SKILL.md" \
  "/home/zhouyj/.codebuddy/skills/bioinfo-team-protocol/SKILL.md"
do
  if [ "$agent" = "bioinfo-team-protocol" ] && [ "$f" = "/home/zhouyj/.codebuddy/skills/bioinfo-team-protocol/SKILL.md" ]; then
    continue
  fi
  if [ ! -r "$f" ]; then
    echo "[手册注入失败] 读不到 $f"
    continue
  fi
  echo "===== 已自动注入（agent=$agent）：$f ====="
  cat "$f"
  echo
done

exit 0

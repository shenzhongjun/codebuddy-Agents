#!/usr/bin/env bash
# CodeBuddy 配置双机同步脚本（两台机器各放一份 ~/.codebuddy/sync.sh）
# 用法:
#   sync.sh          提交本地变更 + 拉取 + 推送（默认，日常用这个）
#   sync.sh pull     只拉取
#   sync.sh push     只提交并推送
set -euo pipefail
cd "$(dirname "$0")"

commit_local() {
    git add -A
    if ! git diff --cached --quiet; then
        git commit -m "配置更新 $(date '+%F %T') @ $(hostname)"
    fi
}

has_remote() {
    git remote | grep -q .
}

case "${1:-sync}" in
    pull)
        has_remote && git pull --rebase --autostash || echo "未配置远程仓库，跳过拉取"
        ;;
    push)
        commit_local
        has_remote && git push || echo "未配置远程仓库，仅本地提交"
        ;;
    sync)
        commit_local
        if has_remote; then
            git pull --rebase --autostash
            git push
        else
            echo "未配置远程仓库，仅本地提交"
        fi
        ;;
    *)
        echo "用法: $0 [sync|pull|push]" >&2
        exit 1
        ;;
esac
echo "完成。"

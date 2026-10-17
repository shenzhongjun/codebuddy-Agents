---
name: 本会话定位：全局配置与升级专用
description: 此会话专门负责 CodeBuddy 全局配置（~/.codebuddy）管理与版本升级操作
type: project
---

本会话专门用于操作 CodeBuddy 全局配置、升级相关事项。

**Why:** 用户希望配置管理集中在固定会话，避免在其他项目会话里误改全局配置。

**How to apply:** 涉及 ~/.codebuddy 下 settings.json、agents、skills、plugins、statusline、sync.sh、git 同步仓库（github:shenzhongjun/codebuddy-config，双机同步）的操作在此会话进行；配置变更后一般需跑 ~/.codebuddy/sync.sh 同步到远程。

关键背景（2026-10-16 现状）：
- 升级方式：npm 全局包 `npm install -g @tencent-ai/codebuddy-code@latest`（装在 ~/.npm-global），当前 2.168.0（2026-10-16 由 2.164.0 升级）
- 模型 glm-5.3-flash，bypassPermissions + rm/rmdir 白名单 + 系统目录 deny 黑名单
- statusline 为自写脚本 statusline-command.sh（路径/主题/ctx用量/模型；曾因计费是积分制回退掉成本/时长显示）
- 自定义 agents/skills 均为生信四角色协作体系（supervisor/worker/两审）
- AI_QC (/mnt/share09/AI_QC) 等项目无项目级 .codebuddy/CODEBUDDY.md，项目配置仅存在于 ~/.codebuddy/projects/*/memory/（AI_QC、report_pipeline、RNA_IKZF1、Salus_RNA、share02-zhouyj 等有 memory）

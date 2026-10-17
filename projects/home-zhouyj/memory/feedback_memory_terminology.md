---
name: 记忆术语口径
description: 用户术语约定——"全局记忆"专指 ~/.codebuddy/CODEBUDDY.md（跨项目通用）；各启动目录的记忆统称"项目记忆"，地位同级
type: feedback
---

用户对记忆术语的固定口径（2026-10-17 约定）：

- **全局记忆** = `~/.codebuddy/CODEBUDDY.md`，任何目录新开的会话都加载的真全局记忆
- **项目记忆** = 各启动目录各自的 Auto Memory（如 `/home/zhouyj` 的 `~/.codebuddy/projects/home-zhouyj/memory/`），与任何其他项目的记忆**同级**，没有主次

**Why:** 用户指出 /home/zhouyj 的记忆只是"碰巧总从家目录启动才像全局"，它和其他项目的记忆本质同级。为了避免以后沟通歧义（例如用户说"写进全局记忆"时我却写进项目记忆），固定此口径。

**How to apply:** 用户说"全局记忆/写进全局"→ 写 `~/.codebuddy/CODEBUDDY.md`（需在同步白名单内则同步）；说"记到项目记忆"→ 写当前项目的 memory 目录。拿不准时问一句。

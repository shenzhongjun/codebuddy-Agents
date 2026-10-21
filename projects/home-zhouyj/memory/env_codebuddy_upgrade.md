---
name: CodeBuddy 升级走 npm
description: 本机 CodeBuddy 升级一律用 npm install -g，不走应用内自更新；/tmp 有 auto 账号残留死锁删不掉
type: feedback
---

本机（zhouyj，uid 3503）升级 CodeBuddy 一律用 `npm install -g @tencent-ai/codebuddy-code@latest`，不要用应用内自更新。

**Why:** /tmp/-tencent-ai-codebuddy-code-update.lock 是同机 auto 账号（uid 3508）2026-10-14 试用时残留的死锁，/tmp 粘滞位导致 zhouyj 删不掉；应用内自更新会撞这个锁报 "Failed to acquire lock"。auto 账号需要登录，用户没用下去。2026-10-21 已用 npm 成功升级 2.168.2 → 2.171.0。

**How to apply:** 用户要求升级 CodeBuddy 时直接 npm 装，跳过锁问题；429 报错是服务端限流（会话开太多或重试过频），提示关闭多余会话稍等重试即可。
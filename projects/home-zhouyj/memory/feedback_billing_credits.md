---
name: 计费是积分制,别用美元成本
description: 用户 CodeBuddy 计费为积分制,total_cost_usd 字段无意义;不要再建议或添加成本显示
type: feedback
---

用户的 CodeBuddy 使用积分计费，stdin JSON 里的 `cost.total_cost_usd`（美元估算）与其真实消耗无关，不要在状态栏或其他地方显示/建议美元成本。

**Why:** 2026-10-14 我在状态栏加了 `$0.12` 成本显示，用户明确不满（"脑残啊美元计价都来了。我用的是积分！"），已回退。

**How to apply:**
- 状态栏保持：目录 | 会话主题 | ctx 百分比 | 模型，不再加成本/时长
- 涉及消耗统计时用积分口径（context_window 的 token 数可用），不引用 total_cost_usd
- 给状态栏加任何新字段前先确认单位/口径对用户有意义

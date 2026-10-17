---
name: git/全局配置/同步操作由 CodeBuddy 代劳
description: 用户不会自己用 git，所有 git 操作与全局配置、双机同步操作（pull/push/commit/冲突处理/改配置写文档）都由 CodeBuddy 执行；重要冲突必须先询问用户
type: feedback
---

用户不自己操作 git。凡涉及 git（拉取、提交、推送、分支、冲突处理），直接由 CodeBuddy 代为执行，不需要给用户 git 命令让他自己跑。**全局配置修改与 ~/.codebuddy 双机同步操作也一并由 CodeBuddy 代劳**（用户 2026-10-17 明确委托），改完配置/文档后 commit+push 并汇报结果即可。

**Why:** 用户明确说"我不会自己用git的，都是告诉你让你来弄"（2026-10-14，CodeBuddy 配置双机同步场景）。

**How to apply:**
- 涉及 ~/.codebuddy 同步仓库（及其他 git 仓库）的操作，直接做完并汇报结果，不要贴命令让用户自己执行
- 遇到**重要冲突**（如 settings.json、MEMORY.md 双边修改冲突，或需要二选一的取舍）不要擅自决定，先问用户怎么处理
- 只有在能明确判定一方正确/可自动合并时才自行处理，并在汇报中说明

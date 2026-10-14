---
name: 权限配置生效的验证方法
description: 判断权限配置是否生效时不能把"命令跑通"当成"未弹确认"——工具结果和会话日志都拿不到权限决策信息
type: feedback
---

验证权限/免确认配置是否生效时,**不要用"命令成功执行"作为生效证据**。

**Why:** 2026-09-17 用户让我改删除免确认配置,我跑了几条 `rm` 都返回 exit 0,就断言"生效了",实际上用户那边每条都手动点了确认 —— 手动确认后命令同样成功返回。用户当场指出"你刚才删文件是我手动确认的!"。工具结果里不含权限决策信息,会话 jsonl 也只记录命令和输出,两条路都判断不了。

**How to apply:**
- 判断是否弹窗,直接问用户这一次弹没弹,这是唯一可靠信源。
- 查机制时优先读内置文档:`/home/zhouyj/.npm-global/lib/node_modules/@tencent-ai/codebuddy-code/dist/web-ui/docs/{cn|en}%2Fcli/` 下的 `permissions.md`、`permission-modes.md`、`settings.md`。权限求值链顺序在 permissions.md 开头的表格。
- 配置类改动先跑 `codebuddy config get <key>` 确认 CLI 实际解析到的值,再判断是配置问题还是加载/匹配问题。
- 下结论前自问:这个证据能否区分"我预期的情况"和"相反的情况"?

---
name: 权限确认偏好
description: 用户长期 bypassPermissions 且要求零弹窗；HIGH/CRITICAL 高危确认需 CODEBUDDY_IS_SANDBOX=1 才能 full pass
type: feedback
---

用户长期以 bypassPermissions 模式运行，希望所有命令（含高危删除类）零弹窗自动执行。不要建议用户"重新开启确认"、"谨慎使用"，也不要拿 allow 白名单当万能解。

**Why:** 用户是生信分析工程师，在自己控制的 Linux 工作服务器上跑流程（GWAS/甲基化），频繁执行 find -delete、rm、批量文件操作，弹窗严重打断工作流。曾多次因此发火，认为我记不住他的配置。现状：`~/.codebuddy/settings.json` 配置 `defaultMode: bypassPermissions` + deny 挡灾难删除，allow 仅剩 rm/rmdir 兜底，full pass 靠 `~/.bashrc` 的 CODEBUDDY_IS_SANDBOX=1。

**How to apply:**

1. **正确知识点（官方 iam.md / env-vars.md 确认）**：
   - `bypassPermissions` 默认仍会对 HIGH/CRITICAL 危险命令（如 `find -delete`、`rm` 链）强制弹窗，提示 "requires confirmation every time"——allow 规则和 bypass 都绕不过，这是刻意设计
   - 真正的 full pass：进程环境变量 `CODEBUDDY_IS_SANDBOX=1` 后启动 `codebuddy -y`。**不能**写进 settings.json 的 `env`（唯一被排除的环境变量），只能 `~/.bashrc` export 后从该 shell 重启会话
   - full pass 下 deny 规则仍最高优先级生效（用户的防误删 deny 列表仍在）
   - 复合命令（`&&`/`;`/`|`）会被拆解逐段匹配 allow；重定向 `>` 会使 allow 通配失效
2. 权限配置仅在会话启动时读取，改 settings.json 需重启会话
3. 仍需确认的情形：deny 列表内操作；系统级改动（sudo、/etc）用户可接受询问

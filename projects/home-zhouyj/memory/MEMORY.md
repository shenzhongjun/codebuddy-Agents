# Memory Index

- [权限确认偏好](feedback_permissions.md) — 用户长期 bypassPermissions 要求零弹窗；高危确认需 CODEBUDDY_IS_SANDBOX=1 full pass，别再推销 allow/确认模式
- [权限配置生效的验证方法](feedback_verify_permissions.md) — 命令跑通≠没弹确认,判断只能靠用户确认或查文档
- [批量删除前先 dry-run](feedback_destructive_ops.md) — 批量删除/覆盖前必须先列出将删内容确认,绝不碰项目目录外路径
- [CodeBuddy 配置同步仓库](sync_codebuddy_config.md) — ~/.codebuddy 是 git 仓库，白名单同步到 GitHub 私有仓库 codebuddy-config（家中服务器 + 公司电脑）
- [先解释再执行](feedback_explain_first.md) — 给命令/配置前必须逐部分解释含义、生效范围和副作用，再让用户决定
- [git 操作由 CodeBuddy 代劳](feedback_git_handling.md) — 用户不会 git,操作直接代劳;重要冲突必须先问用户
- [计费是积分制,别用美元成本](feedback_billing_credits.md) — total_cost_usd 无意义,状态栏不再加成本/时长显示

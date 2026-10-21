# Memory Index

- [权限确认偏好](feedback_permissions.md) — 用户长期 bypassPermissions 要求零弹窗；高危确认需 CODEBUDDY_IS_SANDBOX=1 full pass，别再推销 allow/确认模式
- [批量删除前先 dry-run](feedback_destructive_ops.md) — 批量删除/覆盖前必须先列出将删内容确认,绝不碰项目目录外路径
- [CodeBuddy 配置同步仓库](sync_codebuddy_config.md) — ~/.codebuddy 同步到 GitHub codebuddy-config；全局配置/同步操作全由我代劳；权限三层配置见 SYNC.md 第五节
- [记忆术语口径](feedback_memory_terminology.md) — "全局记忆"专指 ~/.codebuddy/CODEBUDDY.md;各启动目录的记忆统称"项目记忆",同级无主次
- [CodeBuddy 升级走 npm](env_codebuddy_upgrade.md) — 应用内自更新会撞 auto 账号残留锁；429=服务端限流，关会话等重试

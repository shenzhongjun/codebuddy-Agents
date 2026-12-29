# policy/ —— 为什么这里要留一层（P0 只写理由，P1 才实现）

CLI 版的安全网是平台的：`settings.json` 的 25 条 `deny` + `bypassPermissions` + `CODEBUDDY_IS_SANDBOX=1`。
LangGraph 版没有这层网：`shell()` 是普通 Python 函数，写错一句就是真的 `rm`。所以这一层必须自己写，
而且**默认保守**（用户已拍板）：allowlist + dry-run + 高危必停，不追求 CLI 版的零弹窗。

P1 要在这里落三件事，缺一不可：

| 层 | 做什么 | 对应 CLI 版 |
|---|---|---|
| 绑定层 | 每个节点 `bind_tools([...])` 显式列表；审核节点列表里没有写工具 | `agents/*.md` 的 `tools:` |
| 策略层 | deny 正则（`rm -rf`、`mkfs`、`dd`、`sudo` 变更类、写 `/etc`、写流程目录）、写路径 jail（仅项目目录 + 自己的报告） | `settings.json` `deny` |
| 审批层 | 高危模式（批量删除、覆盖、`find -delete`）触发 interrupt 确认，而不是绕过 | `CODEBUDDY_IS_SANDBOX=1` 的零弹窗 |

P0 阶段只把初值写进 `config/settings.toml` 的 `[policy]`：`mode = "conservative"`、`allow_repo_write = false`、
`write_jail = "project_only"`。真正拦命令的代码在 P1，验收项是 V4（`rm -rf` / 写流程目录 / 日志疑点三项拦截）。

已知局限（必须写进 P1 的文档，别假装它是安全边界）：正则 deny 挡不住变量间接、旗标换序、相对路径变体；
真正的边界是"执行体没有自由拼命令的能力 + 写路径 jail + 高危必停"这三条叠加。

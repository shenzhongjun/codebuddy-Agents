---
name: CodeBuddy 配置同步仓库
description: ~/.codebuddy 是 git 仓库，白名单同步个人配置到 GitHub 私有仓库 codebuddy-config，用于家里服务器和公司电脑之间保持一致
type: reference
---

- 用户家里这台 Linux 服务器上的 `~/.codebuddy` 已初始化为 git 仓库，远程为 `git@github.com:shenzhongjun/codebuddy-config.git`（私有，branch: master）
- 同步采用白名单 `.gitignore`（默认忽略全部，仅纳入 settings.json、mcp.json、statusline-command.sh、agents/、skills/、sync.sh，以及 projects/home-zhouyj/memory/ 记忆目录）；会话记录、traces、凭据等机器相关内容不同步
- 双机日常同步用 `~/.codebuddy/sync.sh`（自动 commit + pull --rebase + push），由公司机器贡献；完整机制/踩坑/红线见仓库内 `~/.codebuddy/SYNC.md` 交接文档（已纳入同步）；本仓库 git 身份已配置为 zhouyj <zhouyj@example.com>（repo-local）
- 用户 GitHub 账号：shenzhongjun（SSH key 已配好）；家里和公司电脑不在同一网络，GitHub 是中转
- 两台机器均装 Linux 版 CodeBuddy，配置与 projects/home-zhouyj/memory/ 记忆目录都已纳入同步；两边修改后应及时 commit + push，减少 MEMORY.md 冲突窗口
- 用户希望两台机器的 CodeBuddy 配置尽可能保持一致；修改 ~/.codebuddy 下的同步范围内文件后应提交并推送
- **全局配置与同步操作全部由 CodeBuddy 代劳**（用户 2026-10-17 明确委托）：改配置、改文档、commit、push、rebase 处理分歧都直接做，完成后汇报结果即可；仅语义冲突等重大分歧才先问
- 权限三层配置（bypassPermissions / CODEBUDDY_IS_SANDBOX=1 / deny 绊网）及新机部署步骤已写入 ~/.codebuddy/SYNC.md 第五节，公司电脑同步后需手动补 ~/.bashrc 的环境变量

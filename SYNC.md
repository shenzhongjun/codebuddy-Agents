# CodeBuddy 双机配置同步 — 交接文档

> 交接对象：家中服务器（zhouyj，家目录 `/home/zhouyj`）与公司服务器（cancer-master）上的 CodeBuddy 会话。
> 目的：任何一台机器上的 AI 会话接手同步工作时，读这份文档即可了解全部机制、日常操作和历史教训。

## 一、架构

- **中转**：GitHub 公开仓库 `github.com/shenzhongjun/codebuddy-Agents`（branch: master；2026-12-20 由 `codebuddy-config` 改名并转为公开，旧地址靠 GitHub 重定向仍可访问）
- 两台机器不在同一网络，GitHub 是唯一交汇点
- **本仓库 = `~/.codebuddy` 本身**：git 工作区就是真实配置目录，无需软链
- 白名单模式：`.gitignore` 默认 `/*` 忽略一切，仅放行明确列出的条目
- ⚠️ **仓库已公开（2026-12-20 起）**：白名单外的会话转录、项目记忆、凭据、`traces/`、`file-history/` 等一律不得入库；以后在 `.gitignore` 新增放行条目（加 `!`）前，必须先确认内容不含密钥、token、内部地址等敏感信息

### 白名单内容（截至本文档更新）

| 条目 | 说明 |
|---|---|
| `statusline-command.sh` | 状态栏脚本（python3 解析 JSON，显示 路径/会话主题/ctx%；模型名由 CodeBuddy 新版自带，不重复显示） |
| `sync.sh` | 双机同步便捷脚本（自动 commit + pull --rebase + push） |
| `SYNC.md` | 本交接文档 |
| `agents/`、`skills/` | 自定义子代理与技能；全量入库，各机器用 sparse-checkout 决定工作区显示哪些（见「按机稀疏检出」）。**例外（2026-12-30 起移出同步）**：`agents/sysops.md`、`skills/sysops/`（家里机本机运维，本地维护）、`skills/somatic-variant-verification/`（公司机业务 skill，本地维护） |
| `hooks/` | SessionStart hook 脚本（2026-12-21 纳入同步；此前只同步了 settings.json 里的 hook 注册、脚本没跟过去，公司机每会话报 `No such file or directory`）。hook 目录是**目录**，各机必须把它加进 sparse-checkout 清单才会出现在工作区 |

**明确不同步**：`projects/` 全部内容（会话转录 + **各启动目录的 memory/ 项目记忆**）、`traces/`、`logs/`、`history.jsonl`、`user-state.json`、`plugins/`、各项目的 `.codebuddy/`、登录凭据、`mcp.json`（2026-12-21 起移出同步，各机本地维护，MCP 配置可能含 token）、`settings.json`（2026-12-30 起用户要求移出同步，两机各自维护权限、插件、statusLine 等用户级配置；各机文件保留为纯本地文件，`sync.sh` 不会再收录）、`agents/sysops.md` + `skills/sysops/`（家里机本机运维）、`skills/somatic-variant-verification/`（公司机业务 skill，2026-12-30 起移出同步）。

> 记忆分工（2026-11-09 用户定规）：`CODEBUDDY.md` = 用户画像级全局记忆，两台机器同步；各目录的 `memory/` = 工作内容/项目级记忆，**不同步**，两机各自维护。

## 二、日常操作

用户不自己操作 git，**所有 git 动作由 CodeBuddy 代劳并汇报结果**（不要贴命令让用户跑）。

日常同步直接用仓库里的脚本：

```bash
~/.codebuddy/sync.sh        # commit 本地改动 + pull --rebase + push（默认）
~/.codebuddy/sync.sh pull   # 只拉取
~/.codebuddy/sync.sh push   # 只提交并推送
```

### 拉到对方更新时的标准流程

1. `git fetch origin` → `git log master..origin/master` 看新提交
2. `git diff --stat master origin/master` 看涉及文件
3. **先向用户展示差异要点，经同意再合并**——用户明确要求过（特别是 settings.json 这类双边都可能改的）
4. 同意后 `sync.sh`（快进合并）或按用户取舍合并后推送
5. 涉及 statusline 脚本变更时，合并前先用模拟 JSON 实测一遍脚本输出

### 按机稀疏检出（sparse-checkout）

`agents/`、`skills/` 全量入库，每台机器只在工作区摆自己用的那部分。仓库里始终是全部文件，sparse-checkout 只控制工作区显示哪些；未检出的文件 git 标记 skip-worktree，commit / push 不会误删。

**家里机**（排除公司机独有的 skill）：

```bash
cd ~/.codebuddy
git sparse-checkout init --cone
git sparse-checkout set \
  agents \
  skills/agent-system-maintenance skills/bioinfo-audit-final skills/bioinfo-audit-step \
  skills/bioinfo-executor skills/bioinfo-supervisor skills/bioinfo-team-protocol skills/sysops
```

`agents` 必须列出，否则整个 agents 目录从工作区消失；其余六项是家里机自己的 skill（`skills/sysops` 已移出同步、成为本地文件，2026-12-30 起不用也不应再写进清单）。

**公司机**一次性配置：

```bash
cd ~/.codebuddy
git sparse-checkout init --cone
git sparse-checkout set hooks skills/somatic-variant-verification
```

cone 模式只接受目录，根目录文件（CODEBUDDY.md、SYNC.md、settings.json、sync.sh、statusline-command.sh、del-session.sh 等）由 cone 自动包含，不要写进 set；写了会报 `fatal: 'CODEBUDDY.md' is not a directory`（2026-12-02 公司机实测）。

改清单：`git sparse-checkout set <目录清单>`（整条覆盖，不是追加；必须一直带着 `skills/somatic-variant-verification`，漏了本机自己的 skill 会从工作区消失）。
恢复全量：`git sparse-checkout disable`。

> 公司机注意：`skills/somatic-variant-verification` 已于 2026-12-30 移出同步成为纯本地文件（踩坑 10），它不再依赖 sparse-checkout 清单；但旧版 SYNC.md 的清单命令仍带着它，按旧清单执行 `set` 不影响本地文件本身（被 gitignore 忽略的文件 sparse-checkout 不会删除）。

新增自己的 skill 后要同时做两件事：`git add skills/<名字>` 提交推送，并把目录加进本机的 sparse-checkout 清单（否则本机也看不见）。

## 三、历史踩坑记录（教训）

1. **gitignore 白名单需要逐级解禁**：git 无法重新包含"被忽略目录的子路径"。历史上放行 `projects/home-zhouyj/memory/` 用过整条链：`!/projects/` → `/projects/*` → `!/projects/home-zhouyj/` → `/projects/home-zhouyj/*` → `!/projects/home-zhouyj/memory/`。**该链已于 2026-11-09 随"项目记忆不同步"规则整体移除**，教训保留供以后放行其他深层路径参考。
   修改白名单后务必 `git status` 验证只多出了预期文件。
2. **git 身份**：本机无全局 git 身份，曾导致 `sync.sh` commit 失败（`无法自动探测邮件地址`）。已配置 repo-local：`zhouyj <zhouyj@example.com>`。若换机器部署，新仓库同样要配。
3. **老版本 git**：本机 git 不支持 `git init -b <branch>`（默认分支为 master，远程同用 master，勿改名）。
4. **本机无 jq**：statusline 脚本等一律用 python3 解析 JSON。
5. **transcript 结构**：AI 会话标题在 `type:"ai-title"` 行的 `aiTitle` 字段（中文）；`type:"summary"` 行是内部续传摘要（英文），别搞混。statusline 已按此实现。
6. **公司端首次部署**用的是 `git reset --hard origin/master`——只适用于该机器白名单内文件无自定义改动时；有本地改动先备份 `~/.codebuddy`。
7. **`git rm --cached` 后用 pull --rebase 会真删工作区文件**（2026-11-09 公司机实证）：把文件移出索引的提交本身只删索引，但本机 rebase 重放该提交时 git 按"删除"执行，工作区文件一并消失（当时误以为 `--cached` 能一直保住文件，丢了 MEMORY.md 与一份记忆）。停跟踪前先把要保留的文件复制到目录外，合并完成后再放回；操作后必须 `ls` 复查，别只看 `git status`。
8. **停止跟踪根目录配置文件的标准迁移顺序**（2026-12-21 `mcp.json` 移出同步时复核第 7 条机制）：`git rm --cached` 的删除提交被其他机器拉取时，git 按正常删除处理——目标机文件若无本地改动会被直接删除，若有本地改动则 rebase 撞 modify/delete 冲突。迁移步骤：① 操作机先把文件备份到仓库外；② 同一提交内完成 `.gitignore` 删除放行行 + `git rm --cached <文件>` + 本文档写明其他机器恢复步骤；③ **其他机器拉取前先备份该文件**，拉取后若文件消失就从备份恢复；恢复后它已是被忽略的纯本地文件，`sync.sh` 的 `git add -A` 不会再收录。公司机待执行：`cp ~/.codebuddy/mcp.json ~/mcp.json.company-backup-20261221` → `cd ~/.codebuddy && git pull --rebase` → `ls ~/.codebuddy/mcp.json || cp ~/mcp.json.company-backup-20261221 ~/.codebuddy/mcp.json`。
9. **`settings.json` 移出同步（2026-12-30）**：用户要求停止同步，家里机已按踩坑 8 流程撤出（备份在 `~/settings.json.home-backup-20261230`）。**公司机拉取到该删除提交前须先备份自己的 settings.json**，步骤同踩坑 8 第 ③ 条：`cp ~/.codebuddy/settings.json ~/settings.json.company-backup-20261230` → `cd ~/.codebuddy && git pull --rebase` → `ls ~/.codebuddy/settings.json || cp ~/settings.json.company-backup-20261230 ~/.codebuddy/settings.json`。之后两机权限/deny/statusLine 配置各自独立，改动不再互通。
10. **`agents/sysops.md`、`skills/sysops/`、`skills/somatic-variant-verification/` 移出同步（2026-12-30）**：用户要求从 GitHub 仓库拿走且今后不再同步。家里机已按踩坑 8 流程撤出（sysops 备份在 `~/sysops.md.home-backup-20261230` 与 `~/skills-sysops.home-backup-20261230/`）。**公司机 pull 到该提交前必须先备份 somatic skill**：`cp -r ~/.codebuddy/skills/somatic-variant-verification ~/somatic-variant-verification.company-backup-20261230` → `cd ~/.codebuddy && git pull --rebase` → `ls ~/.codebuddy/skills/somatic-variant-verification/SKILL.md || cp -r ~/somatic-variant-verification.company-backup-20261230 ~/.codebuddy/skills/somatic-variant-verification`。恢复后它们是被 gitignore 忽略的纯本地文件，`sync.sh` 的 `git add -A` 不会再收录。家里机工作区文件未动，sysops agent/skill 照常可用。

## 四、红线

- 不同步会话转录、凭据、缓存（见白名单外一切内容）
- **不同步各机的项目记忆**（`projects/*/memory/`）：两台机器只共享 `CODEBUDDY.md` 这份画像级记忆，工作内容/项目级规则各自维护
- **不 force push**；历史分歧用 rebase/merge 解决
- 轻微冲突（双边都改同一文件但语义不互斥、无争议取舍）：直接合并处理，事后必须汇报干了什么（保留/删除/改动了哪些条目），不得让用户不知情
- 重要冲突（双边都改了同一文件且语义冲突）必须先问用户，不得擅自二选一；涉及删除用户既有内容的，按重要冲突先问后改
- 提交信息默认由 `sync.sh` 生成（`配置更新 <时间> @ <hostname>`），便于区分来源

## 五、权限模式与安全守则（2026-10-17 新增，两机必须一致）

用户要求**零弹窗**运行 CodeBuddy，配置分三层，其中一层不随 git 同步，新机器需手动补：

### 1. bypassPermissions（2026-12-30 起各机本地维护，不随 git 同步）

`settings.json` 中 `"permissions": { "defaultMode": "bypassPermissions" }`，普通命令自动放行。settings.json 已移出同步白名单，新机器部署时此文件需手动配置。

### 2. full pass 环境变量（⚠️ 不随 git 同步，需手动配置）

**bypassPermissions 默认仍会对 HIGH/CRITICAL 高危命令（如 `find -delete`）强制弹窗**，唯一开关是进程环境变量 `CODEBUDDY_IS_SANDBOX=1`。它只能写在 shell 环境里（官方刻意排除在 settings.json `env` 之外，防仓库提权）：

```bash
echo 'export CODEBUDDY_IS_SANDBOX=1' >> ~/.bashrc
source ~/.bashrc   # 然后重启 codebuddy 会话
```

新机器部署时**必须执行这一步**，否则高危命令照样弹窗。生效标志：状态栏权限模式名变红。allow 列表只保留 `Bash(rm:*)`、`Bash(rmdir:*)` 兜底（防未 source bashrc 的环境），其余已清空——full pass 生效后 allow 全部多余。

### 3. deny 防误删绊网（2026-12-30 起各机本地维护，不随 git 同步；full pass 下唯一安全网）

约 25 条：`rm -rf /`、`~`、`~/*`、`/*`、`/mnt`、`/etc`、`/usr`、`/var`、`/home` 等灾难路径，`mkfs`、`sudo rm/mkfs/dd`。优先级最高，任何模式都拦。

**局限须知**：deny 是前缀匹配，变量间接（`D=/etc; rm -rf $D`）、旗标换序、相对路径等变体挡不住——它只防"原样照写"的手滑，不是安全边界。

### 4. 行为守则（已写入全局记忆 CODEBUDDY.md，随 git 同步）

- 批量删除/覆盖前必须先 dry-run（列出将删内容）确认后再执行
- 绝不碰项目工作目录之外的路径
- 给命令/配置前必须先逐部分解释含义和副作用，再让用户决定
- git/同步操作全部由 CodeBuddy 代劳，重要冲突先问用户

## 六、快速验证清单

接手后先跑一遍确认环境正常：

```bash
cd ~/.codebuddy
git remote -v                 # 应指向 git@github.com:shenzhongjun/codebuddy-Agents.git
                              # 若仍显示旧名 codebuddy-config，先执行：
                              # git remote set-url origin git@github.com:shenzhongjun/codebuddy-Agents.git
git config user.name          # zhouyj（repo-local）
git status --short            # 看有无未提交改动
echo "FULLPASS=$CODEBUDDY_IS_SANDBOX"   # 应输出 FULLPASS=1（本会话进程内），否则检查 ~/.bashrc
echo '{"workspace":{"current_dir":"/home/zhouyj"},"context_window":{"used_percentage":50,"remaining_percentage":50}}' | ./statusline-command.sh
```

状态栏正常输出即脚本可用；权限改动需重启会话后由用户确认弹窗情况（"命令跑通"≠"没弹窗"，工具结果里没有权限决策信息）。
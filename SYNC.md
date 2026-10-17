# CodeBuddy 双机配置同步 — 交接文档

> 交接对象：家中服务器（zhouyj，家目录 `/home/zhouyj`）与公司服务器（cancer-master）上的 CodeBuddy 会话。
> 目的：任何一台机器上的 AI 会话接手同步工作时，读这份文档即可了解全部机制、日常操作和历史教训。

## 一、架构

- **中转**：GitHub 私有仓库 `github.com/shenzhongjun/codebuddy-config`（branch: master）
- 两台机器不在同一网络，GitHub 是唯一交汇点
- **本仓库 = `~/.codebuddy` 本身**：git 工作区就是真实配置目录，无需软链
- 白名单模式：`.gitignore` 默认 `/*` 忽略一切，仅放行明确列出的条目

### 白名单内容（截至本文档更新）

| 条目 | 说明 |
|---|---|
| `settings.json` | 用户级配置（权限、插件、statusLine 等） |
| `mcp.json` | MCP 服务器配置 |
| `statusline-command.sh` | 状态栏脚本（python3 解析 JSON，显示 路径/会话主题/ctx%/模型） |
| `sync.sh` | 双机同步便捷脚本（自动 commit + pull --rebase + push） |
| `agents/`、`skills/` | 自定义子代理与技能（生信团队协议相关） |
| `projects/home-zhouyj/memory/` | `/home/zhouyj` 项目的记忆目录（两机该路径一致） |

**明确不同步**：`projects/` 其余内容（会话转录）、`traces/`、`logs/`、`history.jsonl`、`user-state.json`、`plugins/`、各项目的 `.codebuddy/`、登录凭据。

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
3. **先向用户展示差异要点，经同意再合并**——用户明确要求过（特别是 settings.json、记忆文件这类双边都可能改的）
4. 同意后 `sync.sh`（快进合并）或按用户取舍合并后推送
5. 涉及 statusline 脚本变更时，合并前先用模拟 JSON 实测一遍脚本输出

## 三、配置层级（重要，曾因此出过混淆事故）

| 层级 | 路径 | 进同步仓库？ |
|---|---|---|
| 用户级 | `~/.codebuddy/settings.json` | **是** |
| 项目级 | `<项目>/.codebuddy/settings.json` | 否 |
| 项目本地 | `<项目>/.codebuddy/settings.local.json` | 否 |

- 会话里点"始终允许"时，规则写入**当时所在项目**的 `settings.local.json`，不是用户级
- 一个会话实际生效的权限 = 三层合并（项目 local > 项目 > 用户）
- 曾发生的事故：用户在 multiomics_pipeline 项目攒了几十条 allow（samtools/plink/awk 等），全写在该项目的 `settings.local.json` 里；另一会话只看用户级文件以为"只有 rm/rmdir"，造成"配置丢失"的误会。**通用命令应提权到用户级 settings.json 才能双机同步**
- `settings.local.json` 按设计是项目私有，不要纳进同步（各项目授权路径不同）
- 权限配置仅在**会话启动时**读取，改完需重启会话才生效

## 四、历史踩坑记录（教训）

1. **gitignore 白名单需要逐级解禁**：git 无法重新包含"被忽略目录的子路径"。放行 `projects/home-zhouyj/memory/` 用了整条链：
   `!/projects/` → `/projects/*` → `!/projects/home-zhouyj/` → `/projects/home-zhouyj/*` → `!/projects/home-zhouyj/memory/`
   修改白名单后务必 `git status` 验证只多出了预期文件。
2. **git 身份**：本机无全局 git 身份，曾导致 `sync.sh` commit 失败（`无法自动探测邮件地址`）。已配置 repo-local：`zhouyj <zhouyj@example.com>`。若换机器部署，新仓库同样要配。
3. **老版本 git**：本机 git 不支持 `git init -b <branch>`（默认分支为 master，远程同用 master，勿改名）。
4. **本机无 jq**：statusline 脚本等一律用 python3 解析 JSON。
5. **transcript 结构**：AI 会话标题在 `type:"ai-title"` 行的 `aiTitle` 字段（中文）；`type:"summary"` 行是内部续传摘要（英文），别搞混。statusline 已按此实现。
6. **合并 statusline 双版本**：两边各自迭代过脚本时，先确认功能等价（模拟 JSON 实测）再取并集，不要盲目覆盖任何一方。
7. **公司端首次部署**用的是 `git reset --hard origin/master`——只适用于该机器白名单内文件无自定义改动时；有本地改动先备份 `~/.codebuddy`。

## 五、红线

- 不同步会话转录、凭据、缓存（见白名单外一切内容）
- **不 force push**；历史分歧用 rebase/merge 解决
- 重要冲突（双边都改了同一文件且语义冲突）必须先问用户，不得擅自二选一
- 提交信息默认由 `sync.sh` 生成（`配置更新 <时间> @ <hostname>`），便于区分来源

## 六、快速验证清单

接手后先跑一遍确认环境正常：

```bash
cd ~/.codebuddy
git remote -v                 # 应指向 git@github.com:shenzhongjun/codebuddy-config.git
git config user.name          # zhouyj（repo-local）
git status --short            # 看有无未提交改动
echo '{"workspace":{"current_dir":"/home/zhouyj"},"context_window":{"used_percentage":50,"remaining_percentage":50}}' | ./statusline-command.sh
```

状态栏正常输出即脚本可用；权限改动需重启会话后由用户确认弹窗情况（"命令跑通"≠"没弹窗"，工具结果里没有权限决策信息）。

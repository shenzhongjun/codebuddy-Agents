# P1 验收记录（执行体闭环 + mock 模型）

> 依据：P1 简报（执行体闭环、mock-only，不接真 LLM、不跑真管线、不联网）。
> 分支：`langgraph/p1`（基于 `langgraph/p0` 的 `235ca38`）。时间：2026-12-30（Asia/Shanghai）。
> 环境：本地 `lg` conda 环境，Python 3.11.18、langgraph 1.3.3、langgraph-checkpoint-sqlite 3.2.0。
> 文内 `<临时目录>` = 测试用的临时项目副本；仓库与 `inputs/` 全程只读。

## 0. 结论一览

| 编号 | 验收项 | 结论 | 证据 |
|---|---|---|---|
| B1 | 端到端跑通 | **通过** | §2.1（退出码 0、`reports/` 4 份、`supervisor/` 5 份、status cursor=3/3） |
| B2 | 崩溃后续跑 | **通过** | §2.2（`CRASH_AFTER=executor:stage2` → rc=9；resume 后完成，stage1 报告 md5 不变、artifacts 无重复） |
| B3 | 状态契约 | **通过** | §2.3（必填 13 键齐、单字段最大 3026 字节、无 key/prompt 全文、audit_brief 恰 4 键、v1 存档被拒） |
| B4 | 只读与写 jail | **通过** | §2.4（16 条危险命令全拒、9 条只读命令全放行、写只限三目录、拒绝理由入 shell_log） |
| B5 | 失败可见 | **通过** | §2.5（ToolError / 产物缺失 → blocked、rc=1、报告标题含"未完成"、全文无"已完成"） |
| B6 | 确定性 | **通过** | §2.6（两次独立 state_dir 跑完，报告字节一致、artifact sha256 一致、13 条响应哈希序列一致） |
| B7 | 不联网 | **通过** | §2.7（拦掉 socket 后 B1 仍 rc=0） |
| B8 | 零改动 | **通过** | §2.8（仓库/`inputs/`/`scripts/` 全部 md5 不变，项目里只新增三个可写目录） |
| B9 | fail-closed | **通过** | §2.9（真 provider 缺 model/base_url → 2；缺 provider → 2；mock 缺剧本 → 2；剧本缺格 → 2 且指明 `plan_stages`） |

全量测试：`Ran 95 tests ... OK`（P0 的 57 个仍全绿，P1 新增 38 个；未设置 `BIOINFO_TEAM_REPO` 时 17 个集成用例 skip）。

## 1. 这一期到底做了什么

一条主图，四个角色里只接了主管与执行体：

```
START → on_run_start(确定性) → requirement_parse(mock) → plan_stages(mock)
      → dispatch(确定性) → executor(mock+工具) → validate_handoff(确定性)
          ├ rework（round<2，带 missing）→ executor
          ├ blocked（round>=2）→ mark_blocked → END
          └ ok → next_stage →（cursor<N → dispatch｜否则 write_report → END）
```

六条铁律的落地点：

| 铁律 | 落点 | 怎么保证 |
|---|---|---|
| 1 prompt 只来自装配器 | `nodes/__init__.py:model_turn` | 节点里没有一处手写 system prompt；`ctx.system_prompt(role)` 背后是 `prompts.assemble` |
| 2 工具名只在 policy | `policy/capabilities.toml` + `tools/registry.py` | 节点只说"我是哪个档案"；`tools_for(profile)` 是唯一出口，doctor 会核"档位 ↔ manifest 的 tools_profile" |
| 3 大块正文落盘 | `tools/shell.py` | stdout > 8KiB 写 `workspace/shell/<sha16>.log`，state 只留路径 + sha256 + 前 40 行 |
| 4 报告路径框架定 | `policy/paths.py` | 模型只给正文；`reports.write` 连 `path` 参数都不接受（传了就是 `unknown_arg`） |
| 5 blocked 非零退出 | `runtime/runner.py` | 退出码只由 `is_blocked(state)` 决定；0 = 终节点真的写了报告 |
| 6 不写死模型名 | `models/registry.py` | provider/model/base_url/key 缺一项就 `ModelConfigError`（退出码 2），绝不回落 mock |

## 2. 逐条证据

### 2.1 B1 端到端（3 阶段假项目）

```
thread_id=proj:demo 退出码=0
  工作报告: reports/工作报告.md
  artifacts: 9
游标：3/3
  - stage1：status=done round=1
  - stage2：status=done round=1
  - stage3：status=done round=1
artifacts：9｜model_calls：13
检查点数：18｜最后节点：write_report
```

产物（全部相对项目根）：

```
reports/工作报告.md  reports/stage1.md  reports/stage2.md  reports/stage3.md
supervisor/需求表.md  supervisor/计划书.md
supervisor/派活-stage1.md  supervisor/派活-stage2.md  supervisor/派活-stage3.md
```

`reports/工作报告.md` 标题为 `# 工作报告：已完成`，阶段表三行状态都是"通过"。

### 2.2 B2 崩溃后续跑

注入 `BIOINFO_TEAM_CRASH_AFTER=executor:stage2`：进程以 `os._exit(9)` 退出，last checkpoint 停在 stage2。
随后 `bioinfo-team resume --project demo` 跑完，退出码 0：

- `reports/stage1.md` 的 md5 与崩溃前一致（已完成阶段不重跑）；
- `artifacts` 按 path 去重（9 条，无重复）；
- `handoff_checks` 三条且全部 `ok=true`；
- status 恢复为 cursor=3/3、三个阶段 done。

**实现要点（踩过的坑）**：硬崩溃后 langgraph 最后一格 checkpoint 的 `next` 是空的，用它判断"有没有跑完"会误判成完成。
所以 `runner.is_finished()` 改用业务语义——只有终节点（`write_report` / `mark_blocked`）才会写
`report_paths["工作报告"]`。

### 2.3 B3 状态契约

| 检查 | 结果 |
|---|---|
| 必填 13 键（project/run/provenance/requirement/plan/stage_runtime/executor_claims/handoff_checks/artifacts/model_calls/report_paths/shell_log/blockers） | 全在 |
| 单字段 ≤ 16KiB | 最大 `model_calls` 3026 字节（整份 state 8305 字节） |
| 无 api key | 测试把 `BIOINFO_TEAM_API_KEY` 设成哨兵值，state 序列化后不含哨兵 |
| 无 prompt 全文 | 取 supervisor bundle 2000–2400 字符切片，state 里不含该片段 |
| `model_calls` 只存哈希 | 每条恰好 6 键，两个哈希都是 64 位十六进制 |
| `audit_brief` 恰 4 键 | 键集合断言 + `inspect.getsource` 断言函数体不出现 `executor_claims` |
| v1 存档被拒 | 造一个 `state_version=1` 的库 → 抛 `StateContractError`，且文件仍在（不自动删库） |

### 2.4 B4 只读与写 jail

拒绝（16 条，全部带理由与规则名）：`rm -rf /`、`ls > f`、`ls >> f`、`cat ... | head`、`ls; rm -rf inputs`、
`ls && rm -rf inputs`、`echo $(whoami)`、`cd ..`、`cd .. && ls`、`cat /etc/passwd`、`find . -delete`、
`find . -exec rm {} ;`、`sed -i ...`、`python -c '...'`、`chmod 777 ...`、`sudo ls`。

放行（9 条）：`pwd`、`ls`、`ls -1 inputs`、`cat inputs/notes.md`、`head -n 2 ...`、`md5sum ...`、
`find inputs -name ...`、`sed -n 1,2p ...`、`cd inputs`。

写路径：`/tmp/x.md`、`../escape.md`、`inputs/x.md`、`scripts/x.md`、`reports/../inputs/x.md` 全部 `JailError`；
`reports/`、`supervisor/`、`workspace/shell/` 三处放行。

被拒命令进 `shell_log`：`exit_code=-1`、`stdout_path=null`、`stdout_head` 首行是"拒绝：…"。

### 2.5 B5 失败可见

注入 ToolError（`raise = { kind = "ToolError", detail = "plink 不存在（剧本注入）" }`）：

```
thread_id=proj:demo 退出码=1 （阻断）
  工作报告: reports/工作报告-未完成.md
# 工作报告：未完成（流程阻断）
## 阻断原因
- toolerror:plink 不存在（剧本注入）
```

产物缺失（执行体两轮都没写报告）：`handoff_checks` 两条都 `ok=false`，第二轮 `round=2` 后转 blocked，
`missing` 里明确写出 `reports/stage1.md`；阻断报告全文不含"已完成"。

### 2.6 B6 确定性

两个独立 state_dir、两份内容相同的项目副本、同一剧本同一 `FAKE_NOW`：

- 所有 `.md` 逐字节相等；
- `artifacts` 的 sha256 集合相等；
- `model_calls` 的 `response_sha256` 序列相等（13 条，且互不重复）；
- 报告里不出现时间戳、`random`、`uuid`。

### 2.7 B7 不联网

把 `socket.socket` 换成"一构造就抛错"的假类，同时拦 `getaddrinfo` / `create_connection`，
B1 仍 rc=0 并写出收工报告。

### 2.8 B8 零改动

运行前后对仓库（跳过 `.git`、`__pycache__`）、`inputs/`、`scripts/` 做全量 sha256 快照，三者完全一致；
项目目录里新增的目录恰好是 `{reports, supervisor, workspace}`。

### 2.9 B9 fail-closed

| 场景 | 退出码 | 提示 |
|---|---|---|
| `provider=openai_compat` 但缺 model/base_url | 2 | `模型槽位 supervisor 缺必填项 ['model','base_url']`，并列出三处可填 |
| 完全没给 provider | 2 | 列出 `--provider` / `BIOINFO_TEAM_PROVIDER` / `config/models.toml` 三处 |
| mock 但没给剧本 | 2 | 要求 `--script` 或 `BIOINFO_TEAM_MOCK_SCRIPT` |
| mock 但没给 `FAKE_NOW` | 2 | 说明 mock 必须给假时钟，禁止读真实时钟 |
| 剧本缺 `plan_stages` 那一格 | 2 | `剧本 ... 缺格：node=plan_stages stage=- round=0 turn=1` |
| 已跑完的 thread 再 run | 2 | 提示加 `--new-run` |

## 3. 已知局限（别当成安全边界）

1. **命令闸门只做字符串层**：正则/分词挡不住变量间接、旗标换序、`$IFS` 之类花招。
   真正的边界是三条叠加——执行体拿不到自由拼命令的能力（档案受限 + 无写命令）、写只走 jail、
   一切拒绝都留痕。
2. **写 jail 只看"相对路径的顶层目录"**：`reports/` 内部可以任意层级，不做更细的命名约束。
3. **mock 的"执行体"不是真执行体**：剧本里的命令是固定的几条只读命令，报告正文也是剧本写的；
   P1 证明的是"闭环、门禁、证据链"，不是"分析正确"。
4. **歧义不做门禁**：`ambiguity:` 前缀的条目不算阻断，报告与需求表单列"待用户确认"；P3 才改 interrupt。
5. **`reports.write` 冲突要 `--force`**：同名不同内容直接 `report_conflict`，不静默覆盖。
6. **v1 存档不迁移**：遇到 `state_version=1` 明确报错并给出"备份 + 重建"两步命令。

## 4. 本期刻意没做（按简报）

真 LLM 调用、真管线、SLURM、审核子图（P2）、门禁与 interrupt（P3）、终审 diff（P3）、
`sysops` / `somatic` 两类（已移出范围，不复活）、LangSmith、改 `agents/`、`skills/`、`hooks/` 与仓库配置。

## 5. 复算命令

```bash
cd <仓库根>/langgraph
PYTHONPATH=src python -m unittest discover -s tests -v                       # 95 个用例
BIOINFO_TEAM_REPO=<仓库根> PYTHONPATH=src python -m unittest discover -s tests -v   # 连真实手册一起核

# 手工跑一遍（假项目副本，写进临时目录）
TMP=$(mktemp -d) && cp -r tests/fixtures/project "$TMP/proj"
export BIOINFO_TEAM_REPO=<仓库根> BIOINFO_TEAM_STATE_DIR="$TMP/state" \
       BIOINFO_TEAM_PROVIDER=mock BIOINFO_TEAM_FAKE_NOW=2026-12-30T00:00:00+08:00 \
       BIOINFO_TEAM_MOCK_SCRIPT="$PWD/tests/fixtures/mock/e2e.toml"
PYTHONPATH=src python -m bioinfo_team.runtime.cli run --project demo --root "$TMP/proj" --type gwas
PYTHONPATH=src python -m bioinfo_team.runtime.cli status --project demo
PYTHONPATH=src python -m bioinfo_team.runtime.cli graph --mermaid
```

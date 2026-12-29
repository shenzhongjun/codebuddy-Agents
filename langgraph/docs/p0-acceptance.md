# P0 验收记录（LangGraph 移植）

> 依据：`P0实施简报.md` §4、§7；《LangGraph移植方案》§7 P0；`audit/P0审核报告.md`（整改项 F1–F13）。
> 记录时间：2026-12-29（Asia/Shanghai）。本期范围：P0-02、P0-03、P0-04、P0-05、P0-08、P0-09 的沙箱可完成部分。
> **未执行**：P0-01（conda 环境）、P0-06（模型连通）、P0-07（基线采集）、patch 落地、骨架迁入仓库——原因见 §6。
> 文内 `<仓库根>` = 手册真源仓库（安装后是 `~/.codebuddy`）；本次执行的环境指纹见 §0.1。

## 0. 结论一览

| 编号 | 验收项 | 结论 | 证据位置 |
|---|---|---|---|
| A1 | 环境可重建 | **未在沙箱验证**（需本地 conda） | §6.1 |
| A2 | 四角色可生成（12 bundle） | **通过** | §2 |
| A3 | 裁剪规则正确 | **通过**（`tests/test_trim_matrix.py` 可复算，12 组合） | §3 |
| A4 | 哈希稳定且敏感 | **通过** | §4 |
| A5 | 失败可见 | **通过**（两处注入 + doctor 侧协议缺件） | §5 |
| A6 | 基线可对照 | **未做**（历史项目不在沙箱） | §6.2 |
| A7 | 零改动 | **通过**（`git status --porcelain --ignored` 为空、HEAD 未变、22 个文件 md5 见 §7） | §7 |
| A8 | 记录完整 | **通过**（本文件，含 §11 整改记录） | 全文 |

### 0.1 环境指纹（示例环境，不是要求）

| 项 | 值 |
|---|---|
| 执行环境 | Team 沙箱（Linux，无网络）；实测 Python 3.13.5、git 2.47.3 |
| `<仓库根>` | 沙箱内的只读挂载点（每次任务不同，故文中不写死）；本次 HEAD = `62ef27b`，分支 = Team 任务分支（非 detached） |
| 状态目录 | `~/work/team-state`（沙箱内即 `$HOME/work/team-state`） |
| 依赖状态 | 未安装 `langgraph`/`langchain_core`（沙箱无网络）→ `doctor` 该项如实 FAIL |

> 哈希与 bundle 内容不含上表任何一项（路径、主机名、时间都不参与），换机器可复现——审核报告已在另一沙箱实证。

---

## 1. 交付物与运行期目录

### 1.1 代码（草稿区，未进仓库）

`draft-langgraph/`

```text
pyproject.toml  langgraph.json  README.md
src/bioinfo_team/
├── graph/main.py                 # 占位最小图 start → noop → finish（+ mermaid 输出）
├── graph/registry.py             # 节点/子图注册表（P0 空表）
├── prompts/manifest.toml         # 装配清单：角色 → 源文件 → 协议开关 → 裁剪规则 → 模型槽位
├── prompts/assemble.py           # 逐小节拼接 + 白名单裁剪 + 子树裁剪记录 + 缺件即失败
├── prompts/hashing.py            # bundle 哈希与 provenance
├── config/settings.toml          # 路径（仅 3 键接线）、P1 占位项（标注"未接线"）
├── config/models.example.toml    # 模型槽位样例（无真实模型名、无凭据）
├── runtime/cli.py                # doctor / prompt list·show·diff / bundle snapshot / graph
├── runtime/state.py              # ProjectState / StepAuditState / FinalAuditState 字段定义
└── policy/README.md              # P1 策略层：为什么必须留这一层
tests/_fake_repo.py               # 假手册（假名假数字，不复制真实手册）
tests/test_manifest.py            # 清单完整性 + doctor 检查项（含协议缺件、未接线配置）
tests/test_assemble.py            # 裁剪规则与失败路径（含子树裁剪记录）
tests/test_bundle_hash.py         # 哈希稳定与敏感
tests/test_trim_matrix.py         # 真实手册的 12 组合（4 角色 × 3 类型）裁剪矩阵（BIOINFO_TEAM_REPO 启用）
tests/test_docs_lint.py           # 文档围栏/路径一致性防回归
docs/p0-acceptance.md             # 本文件
```

### 1.2 迁入草案（未执行）

`drafts/`：`gitignore.patch`、`SYNC.patch`、`migration.md`（步骤/连带影响/回滚/待批准项）。

### 1.3 运行期目录（仓库外）

```text
~/work/team-state/
├── prompts/<hash>/                # 12 个 bundle：bundle.md + provenance.json + sources.txt
├── baseline/                      # 空：P0-07 基线采集（本地机）落在同名下一级
├── logs/                          # 空：P1 起放本地 JSONL trace
└── README.md                      # 目录用途说明
```

---

## 2. A2 四角色可生成（12 个 bundle）

> 范围变更两次：① 运维诊断 `sysops` 按用户 2026-12-29 决定整体移出，角色数 5→4（详见 §12）；
> ② 项目类型 `somatic` 按用户 2026-12-30 决定移出，类型数 4→3，矩阵最终为
> **4 角色 × 3 类型 = 12 个 bundle，无不可生成格**（详见 §12.5）。

```bash
cd draft-langgraph
BIOINFO_TEAM_REPO=<仓库根> PYTHONPATH=src python3 -m bioinfo_team.runtime.cli prompt list
```

```text
角色         gwas            methylation     support
-------------------------------------------------------------
supervisor   可生成          可生成          可生成
executor     可生成          可生成          可生成
audit-step   可生成          可生成          可生成
audit-final  可生成          可生成          可生成

可生成 12 格（4 角色 × 3 类型），不可生成 0 格
模型槽位（真实模型名待 G0-1）：supervisor=supervisor、executor=executor、audit-step=audit-step、audit-final=audit-final
```

落盘：`bundle snapshot --all` → **12 个** `<hash>/`；因为不再有"部分类型不可生成"的角色，输出里**没有** `未装配 N 格` 这一行
（该行是泛化保护逻辑，只在存在跳过的格子时打印）：

```text
全部成功：12 个 bundle，落盘于 …/prompts
```

**结论：4 角色 × 3 类型 = 12 个 bundle 全部生成，无跳过、无静默。**

### 2.1 落盘清单（12 条哈希，含与 4 类型版的对照）

哈希为 **2026-12-30 本机实测**（`~/work/team-state/prompts/`，`lg` 环境）；"旧 bundle_hash"列沿用 12-29 的 4 类型清单记录（前 16 位），本轮未重算。
新哈希全部不同，原因见 §12.3 与 §12.5.3（manifest 整份参与哈希，删条目即改规则版本）。

| 角色 | 类型 | 新 bundle_hash | 旧 bundle_hash（4 类型版，前 16 位） | 正文 md5 与旧版 | 字节 | 裁剪数 |
|---|---|---|---|---|---|---|
| supervisor | gwas | `7bb44cfdc87a99efa123c4edcec3f860eb3cc6dfd574ffd1117a9beb4dfe3c0b` | `2c52228ea817dee4…` | 相同 | 30031 | 1 |
| supervisor | methylation | `19b5a10f9948470fdbf6e05f5083acaf067d97b9ef665606f9c08f318167e004` | `b9a0c222670926c2…` | 相同 | 30102 | 1 |
| supervisor | support | `038e2a079c824edbf91de0569f291331dba2cf493749f6f7d8bd18265035f31c` | `6049225adccb5e07…` | 相同 | 29679 | 1 |
| executor | gwas | `1bb9802a575f6d4bc14b0537ca10b5fdaf177af65a2fee1f3814201cde8ba88b` | `d5a103cd5c685612…` | 相同 | 24300 | 2 |
| executor | methylation | `67f33d609de19ff157ee4d61d0f71abcea5eeb2f3b655344abf6be2565fefd98` | `0f66432e6fd25fb5…` | 相同 | 23384 | 2 |
| executor | support | `a106db419a92c67bcf4b164d161b576c3f613d8757dcf3f87e417eaae3140f95` | `9054c8c4ed38c9f9…` | 相同 | 22811 | 4 |
| audit-step | gwas | `1f51413531fd4d92a517c18cb102278e9d56cd44f08f5e774ef2cb6ffe4c8826` | `564be976e6c01556…` | 相同 | 21048 | 1 |
| audit-step | methylation | `4b21144f8dc07a2f225a747e6e6a680720495407653bba919bda6474c09298d7` | `f75c6b5a1ebf567e…` | 相同 | 20980 | 1 |
| audit-step | support | `6ba406589dcb551444bae7d693fc7f39e5713b5ba7c0db52f5e56228ef660ac7` | `9ae4d886e0bc5445…` | 相同 | 20170 | 2 |
| audit-final | gwas | `b973d2cf648e8b40f8a7af4c14490d3657863fb4dba3eaa607876813e02041d7` | `f9987b09b4aad755…` | 相同 | 20633 | 1 |
| audit-final | methylation | `b8bcdf2e5b2cec233fe5a912ee2d38ef9942d80612982547f27d0cd21335585c` | `c1f581495a75e1e1…` | 相同 | 21729 | 0 |
| audit-final | support | `01eda510383abfd6a31dd0d18c45df50e2ed5226e4e95ca039c279bd29eef1c5` | `192274ee7179310d…` | 相同 | 20633 | 1 |

- 消失的四条：`supervisor × somatic`（旧 `d91240ef…`）、`executor × somatic`（旧 `cb755d1e…`）、`audit-step × somatic`（旧 `204f1d94…`）、`audit-final × somatic`（旧 `1af2d27f…`）。
- 12 个 `bundle.md` 与 12-29 21:46 落盘的 16 条版**逐字节相同**（脚本比对：12/12 md5 全等、字节数相同），说明类型裁剪没有改动任何 prompt 正文。
- 源文件数：4 个角色均为 3 份（agent 定义 + 协作协议 + 角色手册）。

---

## 3. A3 裁剪规则正确

### 3.1 逐角色"进/不进"对照表

裁剪只按**小节标题白名单**（`manifest.toml` 逐条列出标题文本），声明了却找不到 → 装配失败；未声明的**原样保留**。

| 角色 | 类型 | 排除的小节（标题原文） | 小节数 |
|---|---|---|---|
| supervisor | gwas | `8.2 甲基化项目检查单与监控` | 37 |
| supervisor | methylation | `8.1 GWAS 项目` | 37 |
| supervisor | support | `8. 项目类型专属（按需读）`（子树整体，连带 8.1、8.2；`removed_titles` 已记录） | 35 |
| executor | gwas | `3. 甲基化（仅甲基化项目读）`、`5.3 甲基化专用` | 27 |
| executor | methylation | `2. GWAS（仅 GWAS 项目读）`、`5.2 GWAS 专用` | 27 |
| executor | support | 上述四条全部 | 25 |
| audit-step | gwas | `甲基化审核基线` | 25 |
| audit-step | methylation | `各阶段独立复算样例（GWAS）` | 25 |
| audit-step | support | 上述两条 | 24 |
| audit-final | gwas / support | `4.5 甲基化审核基线` | 27 |
| audit-final | methylation | 无（见 3.3） | 28 |

协议注入：4 个角色 × 3 类型 = 12 个组合全部注入 `skills/bioinfo-team-protocol/SKILL.md`（`protocol = true` 显式声明）。

### 3.2 可复算：`tests/test_trim_matrix.py`

整改 F4：原验收里的"31/31 断言"脚本未随交付，现落成测试文件（审核报告提出的缺口）。

```bash
BIOINFO_TEAM_REPO=<仓库根> PYTHONPATH=src python3 -m unittest tests.test_trim_matrix -v
```

覆盖内容（与本文 §3.1 一一对应）：

- 协议注入矩阵：12 个组合逐格 == manifest 声明（全为注入）；
- `executor`：gwas 只留 GWAS 分支、methylation 只留甲基化分支、support 两分支都不留、且**通用小节仍在**（反"整份跳过"）；
- `supervisor`：gwas 无 8.2、methylation 无 8.1、support 连父小节 8 一起裁掉；
- `audit-step`：gwas 无"甲基化审核基线"、methylation 无"各阶段独立复算样例（GWAS）"；
- `audit-final`：gwas/support 无 4.5、methylation 保留 4.5、§3 混合小节三种类型都保留（有意为之）；
- 每个 bundle 首段都是本角色的 agent 定义；
- 范围守卫：manifest 角色集合恰为 4 个（`sysops` 不在其中，防回退式扩散）；
- `supervisor × support` 的 trim 记录中 `removed_titles == ["8.1 GWAS 项目", "8.2 甲基化项目检查单与监控"]`（整改 F3）。

未设置 `BIOINFO_TEAM_REPO` 时整类跳过，不做假断言。

### 3.3 一处刻意的**不裁**（已评审）

`skills/bioinfo-audit-final/SKILL.md` 的 `## 3. 内容正确性与结果合理性（GWAS 关联；甲基化见 §4.5）`
是**跨类型混合小节**：既含 GWAS 专项判据，也含与类型无关的"文件有效性"（PDF `%PDF`、gz 可解、断链 symlink）。
按"只裁标题明确的类型专属小节"原则不裁，理由写在 `manifest.toml` 注释里；连带问题（§4.5 被裁后标题里的"见 §4.5"成悬空引用）记入 §8 待维护第 6 条。

---

## 4. A4 哈希稳定且敏感

### 4.1 同输入两次 → 同哈希

第二次跑 `bundle snapshot --all` 时 12 个全部"已存在"，`bundle.md` 与首次逐字节相同
（实现里"哈希相同但内容不同"会直接报错，见 §5.3）。

### 4.2 换路径不换哈希（证明不含绝对路径/主机名）

把 executor 三份源文件复制到另一路径后装配 → 哈希仍为 `92f480fd…`，与真实仓库完全一致。
审核报告另在**独立沙箱**用不同挂载路径重算成立，属第三方复现。

### 4.3 改一个字 → 哈希必变，`prompt diff` 指到"哪个文件哪一节"

在副本里把 `skills/bioinfo-executor/SKILL.md` §7 红线内一个句号改成叹号（1 个字符）：

```text
hash: 92f480fd… → 5e8106ebf726c65885e3da63cc1347f38d94d01f95429455e8517ded912a433d

变化      源文件                               小节
--------------------------------------------------------------
正文变化    skills/bioinfo-executor/SKILL.md  7. 红线

差异 1 处。
源文件哈希：agents/bioinfo-executor.md 相同 / skills/bioinfo-executor/SKILL.md 092a6f81… → 34e5b438… / 协议 相同
```

审核报告在独立沙箱按同一描述重做，三组哈希**逐字符相同**（该报告 §六）。

### 4.4 哈希与 provenance 的定义（落地值，权威）

- `bundle_hash = sha256(域前缀 "bioinfo-team-prompt-bundle\0v1\0" + 角色 + "\0" + 类型 + "\0" + sha256(manifest 字节) + Σ(相对路径 + "\0" + sha256(源文件字节)))`，源文件按**相对路径**升序。
- **不含**时间戳、绝对路径、主机名、用户名；路径改名 = 规则版本变更，应当可见。
- `provenance.json`：`bundle_hash`、`bundle_sha256`、字节数、各源文件 sha256、`repo_commit`、`manifest.{path,version,sha256}`、`generated_at`、`trims[{source,heading,rule,removed_titles}]`、`environment.{assembler,python,hostname}`（仅存档，不参与哈希）。
- 与简报 §6.3 原文的差异见 §11 F7（已给出可直接粘贴的回写文本）。

---

## 5. A5 失败可见

### 5.1 源文件缺失（注入：把副本里的 agent 定义挪走）

```text
$ … bundle snapshot --role executor --type gwas
EXIT=1
executor      gwas          -                   失败      源文件缺失：…/repo/agents/bioinfo-executor.md
```

`<state>/prompts` 目录**根本没有被创建**（不是空目录），不存在残缺 bundle。

### 5.2 清单里把路径写错（注入：`agents/bioinfo-executor-TYPO.md`）

```text
EXIT=1
executor      gwas          -                   失败      源文件缺失：<仓库根>/agents/bioinfo-executor-TYPO.md
```

### 5.3 doctor 侧同类失败可见（整改 F2）

补查协议文件后，删掉 `skills/bioinfo-team-protocol/SKILL.md`：

```text
FAIL  清单内源文件全部存在   源文件缺失：<仓库根>/skills/bioinfo-team-protocol/SKILL.md
```

单测 `test_manifest.DoctorCase::test_missing_protocol_file_makes_doctor_fail` 固化该行为（整改前 doctor 会漏报）。

### 5.4 其他失败路径（单测覆盖）

- 手册改标题而 manifest 没同步 → `裁剪规则失效：…找不到小节“5.3 甲基化专用”…不允许静默跳过`；
- 清单缺字段 / `trim` 落在未声明类型上 → 加载即报错；
- 源文件越出仓库根（`../x.md`）→ 拒绝；
- 同哈希目录内容被篡改 → 拒绝覆盖。

---

## 6. 沙箱内无法验证的两项

### 6.1 A1 环境可重建

`doctor` 实跑（整改后：多了"配置键已接线"WARN，源文件检查含协议）：

```text
bioinfo-team doctor  0.0.0+p0
结果  检查项                 证据
PASS  Python ≥ 3.11          3.13.5（/usr/bin/python3）
PASS  tomllib 可用           stdlib tomllib 导入成功
WARN  配置键已接线           未接线（P1 才生效，勿依赖）：['assembler.*','graph.*','logging.*','policy.*'] 共 10 键
PASS  手册根可定位           <仓库根>
PASS  5 个 agent 定义齐全    5/5 存在
PASS  装配清单可解析         version=1 roles=5 types=['gwas', 'methylation', 'somatic', 'support']
PASS  清单内源文件全部存在   11 份全部可读（含协作协议）
PASS  状态目录可写           ~/work/team-state
WARN  凭据文件（缺则 warn）  未找到 ~/.config/bioinfo-team/secrets.toml；P0-06 模型连通前补齐
FAIL  运行依赖已安装         缺 ['langgraph', 'langchain_core']（P0-01 在本地 lgteam 环境安装）
PASS  仓库 commit 可读       62ef27b5e2…

汇总：PASS=8 WARN=2 FAIL=1
结论：不通过（['运行依赖已安装']）
EXIT=1
```

沙箱无网络，缺依赖是预期；`doctor` 如实 FAIL 并非零退出，不做"假绿"。A1 的通过线（删环境重建后 `doctor` 全绿）必须在本地 `lgteam` 完成。

### 6.2 A6 基线可对照

历史项目在本地盘，沙箱不可见；本期**未采集**，`~/work/team-state/baseline/` 为空（审核报告已核对无残留、无半成品）。

---

## 7. A7 零改动

```text
$ git -C <仓库根> status --porcelain            → 空
$ git -C <仓库根> status --porcelain --ignored  → 空（连未跟踪/被忽略的新文件都没有）
$ git -C <仓库根> rev-parse HEAD                → 62ef27b5e2040cb6101a33a1b83b7d88841b136d
$ git -C <仓库根> symbolic-ref -q HEAD          → refs/heads/<Team 任务分支>（非 detached）
$ git -C <仓库根> ls-files | wc -l              → 32
```

零修改清单 md5（整改前后一致；两轮整改均未触碰仓库）：

```text
93600df219c1a45a01f785d9da247719 .gitignore
df20bcca461db982bc2b53456b85ebaa settings.json
72bd7e8571fc05cd3c12b1bf645a8e52 sync.sh
c0677fc57c35a01735c1438e91045beb SYNC.md
bb2ec88955e4150ecd27bb51130a234d README.md
b6600818d82b1ff6d4c9d8692d3edda1 CODEBUDDY.md
8ea1cce6fe4187af4f4a873f2a1858ef statusline-command.sh
4147b49537dede41b3064d8cc773a774 del-session.sh
91454c37716148a6f0fe18199b9b08ff agents/bioinfo-audit-final.md
78e857adb65c5e7d29dc4e543c3d7080 agents/bioinfo-audit-step.md
81eae3bbfdff390693347d4624dae966 agents/bioinfo-executor.md
9e74b8d4bfc7beed5f5b024820e08cdf agents/bioinfo-supervisor.md
888e3e487fd8b926e682be4f3ff79b8e agents/sysops.md
b37bb447ef84faa3e3add87e943e8dc9 skills/agent-system-maintenance/SKILL.md
13f17f5fb4a29a31a25c33c15c41005a skills/bioinfo-audit-final/SKILL.md
6ac015c6844f303ef4413edeee939fd8 skills/bioinfo-audit-step/SKILL.md
16ac30eb54f946af115197b406712327 skills/bioinfo-executor/SKILL.md
01d61816d9a3961dc1c39cd58a012df2 skills/bioinfo-supervisor/SKILL.md
032760dd1052567c185ede3c26e4016f skills/bioinfo-team-protocol/SKILL.md
3c2967e016f2216b1e8d3ab13a395df9 skills/somatic-variant-verification/SKILL.md
cf0ba483b0eed78de4f93d033415930e skills/sysops/SKILL.md
6e7eae1141e1e4959908b5cdb9947a6f hooks/inject_bioinfo_manuals.sh
```

不提交、不推送、不 `git add`、不切分支；patch 只在 `--check`（dry-run）与 `/tmp` 的临时 clone 里应用过。

---

## 8. 待维护清单（手册侧问题，本次不改，交 `agent-system-maintenance`）

| # | 现象（证据） | 影响 | 建议 |
|---|---|---|---|
| 1 | `README.md` 与 `agents/bioinfo-supervisor.md` 写"4 个角色/6 个技能"；实际 `agents/` 5 个文件、`skills/` 8 个目录 | 文档滞后 | 维护流程一次一条改文 |
| 2 | `skills/bioinfo-supervisor/SKILL.md` §1 写"本手册与协作协议已由 SessionStart hook 注入" | 移植后装配改为"节点构造时编译"，该句失真 | 改平台无关表述，注入方式移到实现说明（知识分层） |
| 3 | 协议 §5/§9.1 混入 `TeamCreate`、`Monitor` 非阻塞、`TaskOutput`、"禁用 `Agent(resume=)`" | 照搬会得到 LangGraph 无法执行的 SOP（方案附录 B 第 1、2 条） | P4 前完成知识分层；本期装配器**原样注入**协议，不做裁剪 |
| 4 | `skills/bioinfo-audit-final/SKILL.md` §3 是 GWAS/通用混合小节 | 甲基化 bundle 里仍带 GWAS 专项判据（§3.3） | 拆成"§3 GWAS 内容正确性"+"通用文件有效性"后再按类型裁 |
| 5 | `hooks/inject_bioinfo_manuals.sh` 写死 `/home/zhouyj/...`，靠 `/proc` 反查角色 | 移植后 hook 无用；留着手册会出现两套注入口径 | P1 删 hook 注册与脚本（属"改仓库"，需批准） |
| 6 | `audit-final × gwas/support` 的 bundle 里，`## 3. 内容正确性与结果合理性（…甲基化见 §4.5）` 中的"§4.5"已被裁掉（审核报告 F6） | 审核员会去找不存在的小节；不影响功能 | 与第 4 条拆节一起做；P0 不为此扩大实现（不做标题改写） |

---

## 9. 复现命令（沙箱内可跑）

```bash
cd draft-langgraph
export BIOINFO_TEAM_REPO=<仓库根>
export PYTHONPATH=src

python3 -m compileall -q src tests                        # 语法检查
python3 -m unittest discover -s tests -v                  # 全量单测（含真实仓库用例）
python3 -m unittest tests.test_trim_matrix -v             # A3 裁剪矩阵（需 BIOINFO_TEAM_REPO）
python3 -m bioinfo_team.runtime.cli doctor                # 自检（沙箱预期 FAIL：运行依赖未装）
python3 -m bioinfo_team.runtime.cli prompt list           # 角色 × 类型矩阵
python3 -m bioinfo_team.runtime.cli prompt show executor --type gwas > /tmp/prompt.md   # stdout 为纯 bundle
python3 -m bioinfo_team.runtime.cli bundle snapshot --all # 落盘 + 哈希 + 未装配格提示
python3 -m bioinfo_team.runtime.cli prompt diff executor --type gwas
python3 -m bioinfo_team.runtime.cli graph --mermaid

git -C <仓库根> apply --check drafts/gitignore.patch drafts/SYNC.patch
```

---

## 10. 未决项（阻塞谁）

| # | 未决项 | 阻塞 | 责任 |
|---|---|---|---|
| 1 | G0-1 模型接入方式与凭据归属 | P0-06 全部、P1 起所有 LLM 节点 | 用户 |
| 2 | 本地建 `lgteam` 环境并锁依赖（P0-01） | A1、`doctor` 全绿、`langgraph dev` | 用户（本地机） |
| 3 | P0-06 模型最小连通 | P1 起所有 LLM 节点 | 用户（凭据 + 本地机） |
| 4 | P0-07 基线六件套 | A6、P1 切口 A（GWAS 只读复算）的对照答案 | 用户（本地机） |
| 5 | `drafts/*.patch` 是否应用、`sparse-checkout` 怎么调（L-6） | 两台机器同步、`langgraph/` 入仓 | 用户（两台机在线时） |
| 6 | `draft-langgraph/` → 仓库 `langgraph/` 迁入时机（L-7） | 后续所有代码落点 | 用户（需明确批准"改仓库"） |
| 7 | 公司机是否纳入 `langgraph/` 与本地依赖/联网可达性 | 公司机试点（P5 之后） | 用户 |
| 8 | `README.md` 定位是否改（"无应用代码、无构建步骤"） | 文档一致性 | 用户（走维护流程） |
| 9 | **【P1 阻塞项】tools 白名单的唯一真源**（审核报告 F13）：装配剥掉了 frontmatter，P1 的 `bind_tools()` 清单从哪来（manifest `tools` 段 / 独立策略表 / 运行时读 frontmatter）没有定 | P1 绑定层（`executor`/`audit-*` 的工具集）起步 | 用户拍板方案；P0 不实现 |
| 10 | 简报 §6.3 哈希定义的文档回写（F7 的正文见 §11） | 后续照简报重写哈希会得到不同值 | 用户（我不改你的方案/简报文档） |
| 11 | 运维诊断已整体移出范围：`agents/sysops.md`、`skills/sysops/` 仍在 CLI 版仓库里生效 | 两版角色数不一致（CLI 5 / 移植 4），文档口径需一次说清 | 用户（走维护流程；本次不改仓库） |

---

## 11. 整改记录（对应 `audit/P0审核报告.md`）

### 11.1 逐条

| 问题号 | 改了什么 | 验证证据 |
|---|---|---|
| **F1** 配置与实现脱钩 | 按审核建议选"标注未接线 + doctor WARN"：`settings.toml` 删除无人读取的 `[paths] manifest`，`[graph]/[policy]/[logging]/[assembler]` 逐节标注"P1 未接线，勿依赖"；`cli.py` 新增 `WIRED_SETTING_KEYS` 与"配置键已接线"检查项 | `doctor` 输出 `WARN 配置键已接线 未接线…共 10 键`；单测 `DoctorCase::test_unwired_settings_keys_are_reported_as_warn`、`test_all_wired_settings_keys_pass` |
| **F2** doctor 漏查协议文件 | `collect_checks()` 中把 `protocol_file` 并入必查源文件（任一角色 `protocol=true` 时），证据文案改为"N 份全部可读（含协作协议）" | 删协议文件后 `FAIL 清单内源文件全部存在 源文件缺失：…/skills/bioinfo-team-protocol/SKILL.md`；单测 `test_missing_protocol_file_makes_doctor_fail` |
| **F3** provenance 裁剪记录不展开子树 | `assemble._render_file()` 的 `walk()` 对被裁子树追加 `removed_titles`（递归收集子标题）；provenance 每条 trim 现为 `{source,heading,rule,removed_titles}` | 单测 `test_parent_trim_records_child_titles`、`test_leaf_trim_has_empty_removed_titles`、`test_trim_matrix::test_supervisor_support_trim_records_children`（`["8.1 GWAS 项目","8.2 甲基化项目检查单与监控"]`） |
| **F4** A3 断言脚本未随交付 | 新增 `tests/test_trim_matrix.py`：真实手册 16 组合（原 17）的裁剪矩阵，`BIOINFO_TEAM_REPO` 启用 | `python3 -m unittest tests.test_trim_matrix -v` 通过；本文 §3.2 改为"命令 + 覆盖清单" |
| **F5** 回滚命令会清掉 sparse-checkout | `drafts/migration.md` §4 改为 `git sparse-checkout set $(git sparse-checkout list \| grep -vx 'langgraph')`，并加"`set` 是整条覆盖"的风险提示 | 文档 diff；命令语义与 §3.2 的提醒一致 |
| **F6** §4.5 悬空引用 | 只记录，不实现（审核建议 P0 不处理） | 本文 §8 第 6 条 |
| **F7** 哈希契约文字与实现不一致 | 不改你的方案/简报文档；本文 §4.4 落成"权威定义"，并在 §10 记为待你回写的 1 条（可直接粘贴的替换文字见 11.2） | 本文 §4.4；F1–F13 整改期内哈希实测未变（当时 17 个全部"已存在"），后续范围变更导致刷新见 §12.3 |
| **F8** `snapshot --all` 不提被跳过的格 | 保留泛化逻辑：末尾新增"未装配 N 格：角色×类型（原因）"，仅在有跳过格时打印 | 整改当时输出 `未装配 3 格：sysops×gwas/methylation/somatic（…）`；本次范围缩为 4 角色后已无跳过格，该行不再出现，`prompt list` 末尾改为汇总"可生成 16 格 / 不可生成 0 格" |
| **F9** 注释里出现具体模型名 | `models.example.toml` 改为"现行 CodeBuddy 侧的两个全局模型标识（见开放问题 1）"，不再写具体串 | 全草案区检索两个平台模型标识前缀（两个厂商名 + 版本号形态）→ 0 命中；检测命令本身也用变量拼前缀，避免文档自命中 |
| **F10** 未闭合代码围栏 | **复核未复现**：`grep -n '```' src/bioinfo_team/policy/README.md` 无命中，文件以正常段落结尾。为避免将来引入，新增 `tests/test_docs_lint.py` 断言三份交付文档围栏数为偶数 | `test_docs_lint::test_code_fences_are_balanced` 通过；本文 §11.2 记"未复现" |
| **F11** 文档写死沙箱路径/分支名 | 本文用 `<仓库根>`/`<Team 任务分支>`，环境指纹集中到 §0.1；`drafts/migration.md` 同步改为 `<仓库根>` | `test_docs_lint::test_no_forbidden_sandbox_paths_in_docs` 通过（该用例扫描"沙箱工作区绝对路径"与"Team 任务分支名前缀"两类串，检测串本身不写进文档） |
| **F12** `prompt show` 污染 stdout | 哈希标记改走 stderr，stdout 只留 bundle | `prompt show … 2>/dev/null > /tmp/prompt.md` 里 `bundle_hash` 行数为 0；stderr 单行输出标记 |
| **F13** tools 白名单契约缺失 | **只记录、不实现**，列为 P1 阻塞项 | 本文 §10 第 9 条 |

### 11.2 需要你决定或回写的两条

**F7（简报 §6.3 回写，建议替换原文）**

> 哈希定义：`sha256(域前缀 "bioinfo-team-prompt-bundle\0v1\0" + 角色名 + "\0" + 项目类型 + "\0"
> + sha256(manifest 字节) + 按相对路径升序的每份源文件 [相对路径 + "\0" + sha256(源文件字节)])`；
> 不含时间戳、绝对路径、主机名；源文件改名视为规则版本变更，应当可见；manifest 整份参与哈希，
> 因而改任一角色的裁剪规则会改变所有角色的哈希。

**F10（审核报告与实测不一致，供你复核）**

> 复核命令：`grep -n '```' src/bioinfo_team/policy/README.md` → 无输出（exit 1）；
> `tail -6 src/bioinfo_team/policy/README.md` → 以"…这三条叠加。"正常结束。
> 若你那边确有围栏残留，请把该文件 md5 发我，我按你的版本重改；本沙箱版本未复现。

### 11.3 整改后的测试与验收

```text
$ python3 -m compileall -q src tests          → OK
$ BIOINFO_TEAM_REPO=<仓库根> PYTHONPATH=src python3 -m unittest discover -s tests
Ran 58 tests … OK        # 整改前 32；新增 test_trim_matrix(17)、test_docs_lint(3)、DoctorCase(4)、
                         # test_assemble 的子树裁剪用例(2)；范围缩为 4 角色后数量不变（original 的 sysops 用例被范围守卫用例替换）
```

- F1–F13 整改没有改变任何 bundle 正文（17 个哈希前后一致）；两次范围变更后依次为 16 个、12 个，正文仍逐字节相同、哈希因清单变更而全部刷新（§12、§12.5）。
- 本文 §2.1 的 12 条哈希与磁盘上 `prompts/*/provenance.json` 逐条比对：**12/12 一致**（脚本化交叉核对）。
- `doctor`：`PASS=8 WARN=2 FAIL=1`（FAIL 仍只有"运行依赖未安装"，沙箱预期）。
- 仓库零改动（§7）：整改后 `git status --porcelain --ignored` 仍为空，`git apply --check` 两份 patch 仍通过。

---

## 12. 范围变更记录（2026-12-29 第二次）

### 12.1 用户决定

> "完全忽略运维诊断（sysops），移植范围改为 4 角色：supervisor、executor、audit-step、audit-final。"

因此本文件、装配清单与测试口径同步由 **5 角色 / 17 bundle** 改为 **4 角色 / 16 bundle**。
仓库侧的 `agents/sysops.md`、`skills/sysops/` **保持原样不动**（只是不再进入装配与自检）。

### 12.2 改了什么

| 文件 | 改动 |
|---|---|
| `src/bioinfo_team/prompts/manifest.toml` | 删除整个 `[roles.sysops]` 段（含 `trim.support`）；头部注释改为"四角色"；末尾加一段"不在移植范围"的说明。**这一改动使 manifest 字节变化 → 16 个哈希全部刷新** |
| `src/bioinfo_team/config/models.example.toml` | 删除 `[slots.sysops]` 与对应槽位说明行（范围外不设槽位） |
| `src/bioinfo_team/runtime/cli.py` | `REQUIRED_AGENT_FILES` 收敛为 4 个在范围内的 agent；doctor 检查项更名"4 个在范围内的 agent 定义齐全"；`prompt list` 末尾改为汇总"可生成 N 格 / 不可生成 M 格"（无跳过格时不再输出空行与 `未装配` 行） |
| `tests/test_trim_matrix.py` | 期望组合数 17→16；删除 `test_sysops_has_no_protocol`，新增范围守卫 `test_manifest_covers_exactly_four_roles` |
| `tests/test_manifest.py` | 真实仓库集成用例的角色集合断言改为 4 个，并写明"sysops 已移出" |
| `docs/p0-acceptance.md` | §0/§1.1/§2/§2.1/§3.1/§3.2/§11.1/§11.3 全部改为 16 组合口径；新增本节 |

未改：`assemble.py`、`hashing.py`、`state.py`、`graph/*`、`drafts/*`（patch 与迁入步骤不受角色数影响）。

### 12.3 与旧 17 个 bundle 的差异（含原因）

1. **少一条**：`sysops × support` 不再生成（旧 hash `3af80761…`、12504 字节）。
2. **16 条哈希全部变化**：哈希定义里 `sha256(manifest 字节)` 是整份清单参与的（§4.4），
   删掉 sysops 段即等于"规则版本变了"，所以连 4 个角色 × 4 类型的既有组合也换了值。
   这是**设计使然**，不是内容漂移的证据；对照见 §2.1 表的"旧 bundle_hash"列。
3. **正文零变化**：16 个 `bundle.md` 与旧版**逐字节相同**（md5 全等，见 §2.1"正文 md5 与旧版"列），
   说明裁剪规则、注入顺序、分段标记都没有被范围调整波及。
4. **provenance 变化**：`bundle_hash` 更新；`trims`、`sources`、`manifest.sha256` 随清单更新；
   `removed_titles`（F3）保持原有内容。

### 12.4 验证证据

```text
$ … bundle snapshot --all                → 全部成功：16 个 bundle
$ ls ~/work/team-state/prompts | wc -l   → 16
$ … prompt list                          → 4×4 全"可生成"；可生成 16 格，不可生成 0 格
$ python3 -m unittest discover -s tests  → Ran 58 tests … OK
$ 交叉核对（脚本）                        → 表格 16 条 vs 磁盘 provenance 16 条，逐字符一致
$ 正文比对（脚本）                        → 16/16 bundle.md md5 与旧版相同；哈希 16/16 已变化
$ git -C <仓库根> status --porcelain --ignored → 空（仓库零改动）
```

---

## 12.5 范围变更记录（2026-12-30 第三次：移除 `somatic` 类型）

### 12.5.1 用户决定

> "sysops 和 somatic 的文件先留着，只保持不同步。" + "把 P0 从 4 类收敛为 3 类（gwas、methylation、support）"

类型数由 4 降为 3，矩阵由 **4 角色 × 4 类型 = 16 格** 收敛为 **4 角色 × 3 类型 = 12 格**。
仓库侧 `skills/somatic-variant-verification/` 保持原样（2026-12-30 已随 master 移出同步白名单），只是不参与装配。

### 12.5.2 改了什么

| 文件 | 改动 |
|---|---|
| `src/bioinfo_team/prompts/manifest.toml` | 5 处 `types` 去掉 `somatic`；删除 4 个 `[roles.*.trim.somatic]` 段；`supervisor.trim.support` 注释改为"售前支持"；末尾加"类型范围"说明。**manifest 字节变化 → 12 个哈希全部刷新** |
| `src/bioinfo_team/runtime/state.py` | `PROJECT_TYPES` 与 `PROJECT_TYPE`（`Literal`）去掉 `somatic` |
| `tests/_fake_repo.py` | 假清单 `types` 与 `[roles.role-a.trim.somatic]` 段同步删除 |
| `tests/test_assemble.py` | `test_somatic_and_support_drop_both_branches` → `test_support_drops_both_branches`（只保留 support） |
| `tests/test_trim_matrix.py` | 组合期望 4×4→4×3；删 `test_executor_somatic_drops_both_branches`；`supervisor × somatic` 两条改为 `× support`（保留父小节子树裁剪覆盖）；`audit-final` 混合小节用例改为 3 类型 |
| `docs/p0-acceptance.md` | §0/§1.1/§1.3/§2/§2.1/§3.1/§3.2/§4.1/§8/§11.3 改为 12 组合口径；新增本节 |

未改：`assemble.py`、`hashing.py`、`cli.py`、`graph/*`（装配逻辑与类型数无关）。

### 12.5.3 与 4 类型版 16 个 bundle 的差异

1. **少四条**：`supervisor/executor/audit-step/audit-final × somatic`
   （旧 hash 分别 `d91240ef…`、`cb755d1e…`、`204f1d94…`、`1af2d27f…`）。
2. **12 条哈希全部变化**：哈希含整份 manifest 字节（§4.4），删 `types` 条目即等于"规则版本变了"。
3. **正文零变化**：与 12-29 21:46 落盘的 16 条版逐格比对，12/12 `bundle.md` md5 全等、字节数相同——
   类型裁剪没有碰任何 prompt 正文。
4. **与 §2.1 旧字节记录不同**：旧表 31104 等数字出自同步 master 之前的手册版本；12-30 同步 master 后
   `agents/*.md`、`skills/bioinfo-*/SKILL.md` 被精简，编译出的正文随之变化，与本次类型裁剪无关。

### 12.5.4 验证证据

```text
$ … compileall                          → compile ok
$ … unittest discover -s tests          → Ran 57 tests … OK
$ … unittest tests.test_trim_matrix     → Ran 16 tests … OK
$ … doctor                              → PASS=9 WARN=2 FAIL=0；types=['gwas','methylation','support']
$ … prompt list                         → 4×3 全"可生成"；可生成 12 格，不可生成 0 格
$ … bundle snapshot --all               → 全部成功：12 个 bundle
$ ls ~/work/team-state/prompts | wc -l  → 12
$ 交叉核对（脚本）                       → 表格 12 条 vs 磁盘 provenance 12 条，逐字符一致
$ 正文比对（脚本）                       → 12/12 bundle.md md5 与 16 条版相同
```

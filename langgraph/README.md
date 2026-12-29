# langgraph/ — bioinfo-team（P1：执行体闭环 + mock 模型）

`codebuddy-Agents` 的 LangGraph 移植。P0 交付了骨架、配置契约、手册装配器与 bundle 哈希；
P1 把**执行体闭环**接上了：主管拆活 → 派活 → 执行体（工具循环）→ 对账 → 收工报告，
模型一侧全部走**剧本驱动的 mock**（不接真 LLM、不跑真管线、不联网）。
审核子图、门禁与 interrupt 在 P2/P3。

**手册唯一真源是仓库根的 `agents/` 与 `skills/`**。本目录只存"装配清单"（哪份文件的哪些小节进哪个角色），
不复制手册正文；渲染产物只写 `<state_dir>/prompts/<hash>/`。

## 安装（本地机）

```bash
conda create -n lg python=3.12 -y           # 本机实际用的是已有 lg 环境（Python 3.11.18）
conda activate lg
cd <仓库根>/langgraph
pip install -e ".[dev]"
bioinfo-team doctor
```

Python 必须 ≥ 3.11（`langgraph-cli` 要求）；不要在这个环境里装 plink/R/genipe——执行体靠
`conda run -n plink ...` 或绝对路径调用既有流程脚本。

## 最小用法

```bash
# 自检：检查项 / 结果 / 证据，任一 FAIL 非零退出（新增"存档可写""能力清单一致""剧本可解析"三项）
bioinfo-team doctor

# P0 的老命令：手册装配
bioinfo-team prompt list                         # 角色 × 项目类型矩阵（含 model_slot/tools_profile）
bioinfo-team prompt show executor --type gwas    # stdout 只输出 bundle（含 <!-- src: 文件 §小节 --> 标记）
bioinfo-team bundle snapshot --all               # 落盘 <state_dir>/prompts/<hash>/
bioinfo-team prompt diff executor --type gwas    # 与最新快照对比，指到"哪个源文件哪一节"

# P1 的新命令：跑流程（P1 只支持 mock）
bioinfo-team run --project demo --root /path/to/proj --type gwas --provider mock \
                 --script tests/fixtures/mock/e2e.toml
bioinfo-team status --project demo               # 固定字段：游标/阶段/报告路径/artifacts/blockers/递归余量
bioinfo-team status --all --json
bioinfo-team resume --project demo               # 从存档继续（不重跑已完成阶段）
bioinfo-team graph --mermaid                     # 真实主图

# P1.5：真模型最小连通（只发一次 chat，不打印 prompt/正文）
bioinfo-team model smoke
```

mock 运行必须给假时钟：`BIOINFO_TEAM_FAKE_NOW=2026-12-30T00:00:00+08:00`（禁止读真实时钟）。
真模型要填 `src/bioinfo_team/config/models.toml`（gitignored）与 `~/.config/bioinfo-team/secrets.toml`（600），
缺任何一项都退出码 2，绝不回落 mock。

崩溃注入（用于验收续跑）：`BIOINFO_TEAM_CRASH_AFTER=executor:stage2`，该节点返回后 `os._exit(9)`。

## 退出码

| 码 | 含义 |
|---|---|
| 0 | 真做完（终节点写了报告、产物齐了） |
| 1 | 阻断或失败（blocked 报告 / 模型节点报错 / 存档异常） |
| 2 | 用法或配置问题（缺 provider/model/key、剧本缺格、参数不对） |

## 配置与路径

| 项 | 默认 | 说明 |
|---|---|---|
| 手册根 | `settings.toml` 的 `paths.repo_root`（`~/.codebuddy`） | 覆盖顺序：`--repo` > `BIOINFO_TEAM_REPO` > settings |
| 状态目录 | `~/work/team-state` | 覆盖顺序：`--state-dir` > `BIOINFO_TEAM_STATE_DIR` > settings；存档是 `<state_dir>/checkpoints.sqlite`（WAL） |
| 装配清单 | 包内 `src/bioinfo_team/prompts/manifest.toml` | 裁剪只按小节标题白名单；每角色还登记 `tools_profile` |
| 能力档案 | 包内 `src/bioinfo_team/policy/capabilities.toml` | 工具名与约束的唯一登记处（节点不列工具名）；`executor` 只读档 + `executor_pilot`（真实项目试点：只能跑项目内已有脚本） |
| 模型槽位 | `src/bioinfo_team/config/models.toml`（gitignored，可缺） | 缺就报缺哪一项，绝不回落 mock |
| 凭据 | `~/.config/bioinfo-team/secrets.toml`（600） | 不入仓库、不入 state、不入 prompt、不入 trace |

`langgraph dev`（学习/可视化入口，仅本机 127.0.0.1）：

```bash
cd <仓库根>/langgraph && langgraph dev     # 读取 langgraph.json，加载主图（不跑流程）
```

## 目录

```
src/bioinfo_team/
  graph/      主图装配（main）、节点/边声明（registry）、条件路由（routers）
  nodes/      start / requirement / planning / dispatch / executor / handoff / report
  models/     base（接口）/ mock（剧本）/ openai_compat（P1 只校验配置）/ registry（槽位解析）
  tools/      registry（按档案发工具）+ fs / shell / reports / references
  policy/     capabilities.toml（档位）+ commands.py（命令闸门）+ paths.py（写 jail）
  runtime/    state（v2 契约）/ projection（四个投影）/ checkpointer / runner / cli
tests/          fixtures（假项目 + mock 剧本）、P1 七个验收用例、P0 的老用例
```

## 测试

```bash
cd <仓库根>/langgraph
PYTHONPATH=src python -m unittest discover -s tests -v                                # 单元 + P1 验收
BIOINFO_TEAM_REPO=<仓库根> PYTHONPATH=src python -m unittest discover -s tests -v     # 连真实手册一起核
```

P0 的装配用例只用假名、假数字的假手册（`tests/_fake_repo.py`）；
P1 的验收用例用 `tests/fixtures/project/`（假项目）与 `tests/fixtures/mock/*.toml`（固定剧本），
每次都在临时目录里复制一份再跑，所以"零改动"可断言。

## 分工与边界

- 本目录只负责角色分工、流程门禁、证据留存这套规则与脚本的**可执行版本**；
- 不写任何生信分析逻辑，不碰历史项目数据；执行体只调用项目里既有的脚本与登记过的只读命令；
- 不接真 LLM、不联网（P1）；模型请求逻辑与真项目试点在 P1.5 单独做。

## 本期不做什么

审核子图与门禁（P2/P3）、终审 diff、真模型请求、真管线与 SLURM、`sysops`/`somatic` 两类、
LangSmith、改 `agents/`、`skills/`、`hooks/`、`settings.json`、`sync.sh`、`SYNC.md`、`CODEBUDDY.md`。

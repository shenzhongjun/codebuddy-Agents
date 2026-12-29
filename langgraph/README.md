# langgraph/ — bioinfo-team（P0 草稿）

`codebuddy-Agents` 的 LangGraph 移植。P0 只交付**骨架 + 配置契约 + 手册装配器 + bundle 哈希**，
不含任何业务节点、不接模型、不做门禁与审核子图（P1 起分批落地）。

**手册唯一真源是仓库根的 `agents/` 与 `skills/`**。本目录只存"装配清单"（哪份文件的哪些小节进哪个角色），
不复制手册正文；渲染产物只写 `~/work/team-state/prompts/<hash>/`。

## 安装（本地机，P0-01）

```bash
conda create -n lgteam python=3.12 -y
conda activate lgteam
cd ~/.codebuddy/langgraph
pip install -e ".[dev]"      # 或 uv pip install -e ".[dev]"，锁定后提交 lock 文件
bioinfo-team doctor
```

Python 必须 ≥ 3.11（`langgraph-cli` 要求）；不要在这个环境里装 plink/R/genipe——执行体靠
`conda run -n plink ...` 或绝对路径调用既有流程脚本。

## 最小用法

```bash
bioinfo-team doctor                              # 自检：检查项 / 结果 / 证据，任一 FAIL 非零退出
bioinfo-team prompt list                         # 角色 × 项目类型矩阵
bioinfo-team prompt show executor --type gwas    # stdout 只输出 bundle（含 <!-- src: 文件 §小节 --> 标记）
bioinfo-team bundle snapshot --all               # 落盘 ~/work/team-state/prompts/<hash>/，并列出未装配的格子
bioinfo-team prompt diff executor --type gwas    # 与最新快照对比，指到"哪个源文件哪一节"
bioinfo-team graph --mermaid                     # 占位最小图（P0 只 start → noop → finish）
bioinfo-team run|status|gate                     # P1/P3 未实现，给明确提示
```

`prompt show` 的哈希摘要打到 stderr，所以 `bioinfo-team prompt show executor --type gwas > system.md` 得到的是纯 prompt。
`doctor` 会把 `settings.toml` 里"写了但 P0 还没接线"的键列成 WARN——看到 WARN 说明该键当前改了不起作用。

全局参数要写在子命令**前面**：`bioinfo-team --repo <仓库根> --state-dir <目录> bundle snapshot --all`。

## 配置与路径

| 项 | 默认 | 说明 |
|---|---|---|
| 手册根 | `settings.toml` 的 `paths.repo_root`（`~/.codebuddy`） | 覆盖顺序：`--repo` > `BIOINFO_TEAM_REPO` > settings |
| 状态目录 | `~/work/team-state` | 覆盖顺序：`--state-dir` > `BIOINFO_TEAM_STATE_DIR` > settings |
| 装配清单 | 包内 `src/bioinfo_team/prompts/manifest.toml` | 裁剪只按小节标题白名单，改手册标题要同步改它；换清单用 CLI `--manifest`（`settings.toml` 不配此项） |
| 模型槽位 | `src/bioinfo_team/config/models.example.toml` | 只有槽位与"从哪读 key"，真实模型名待 G0-1 |
| 凭据 | `~/.config/bioinfo-team/secrets.toml`（600） | 不入仓库、不入 state、不入 prompt、不入 trace |

`langgraph dev`（学习/可视化入口，仅本机 127.0.0.1）：

```bash
cd ~/.codebuddy/langgraph && langgraph dev     # 读取 langgraph.json，加载占位图
```

## 测试

```bash
cd ~/.codebuddy/langgraph
PYTHONPATH=src python3 -m unittest discover -s tests -v
BIOINFO_TEAM_REPO=~/.codebuddy PYTHONPATH=src python3 -m unittest discover -s tests -v   # 连真实仓库一起核
```

测试只用假名、假数字的假手册（`tests/_fake_repo.py`），不复制真实手册，也不带任何项目数据。

## P0 不做什么

- 不建业务节点、不接 LLM、不做审核子图与门禁（P1–P3）。
- 不写任何生信分析逻辑，不碰 `~/work/multiomics_pipeline` 与历史项目。
- 不改 `agents/`、`skills/`、`hooks/`、`settings.json`、`sync.sh`、`SYNC.md`、`README.md`、`CODEBUDDY.md`。

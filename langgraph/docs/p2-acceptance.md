# P2 验收记录：审核子图 audit-step / audit-final（mock-first）

> 分支 `langgraph/p2`，基线是 P1 HEAD `7744313`。合并策略：不合并 master，P3 从本分支继续。
> 本文件逐条记录 C1–C11 的结果、与 P1 的接口变更、与 P2 简报的差异，以及"本轮 0 次真模型调用"的证据。

## 1. 这一轮做了什么

一句话：把"审核"从一句口号变成图上的两段真实流程 —— 每个阶段跑完必须过逐步审核（audit-step），
所有阶段跑完必须过终审（audit-final），审核不通过就回炉，回炉超限就阻断。

- 新增两张子图（`graph/audit/step.py`、`final.py`），五个节点：`open_brief`（确定性）→ `inspect`（LLM + 只读工具）
  →（终审多一个 `diff`，确定性）→ `verdict`（LLM）→ `write_audit_report`（确定性）。
- 新增 `audit/` 纯函数包：`brief`（简报校验 + 落盘快照）、`independence`（读黑名单）、`verdict`（结论校验）、
  `diff`（清单级交付差异）。
- 主图接线：`validate_handoff` 通过 → `audit_step` →（通过/偏差）`next_stage`；`next_stage` 走完 → `audit_final` → `write_report`。
- state 升到 v3（只加字段）；审核库独立成 `<state_dir>/checkpoints_audit.sqlite`。
- 审核打回 → 执行体返工（报告名 `_r<n>`，首发不覆盖）；返工超限/升级/审核失败 → blocked + 退出码 1。

## 2. C1–C11 逐条结果

全部通过（`Ran 136 tests ... OK`，其中 P1 的 B1–B9 一并回归）。

| 编号 | 要求 | 结果 | 证据 |
| --- | --- | --- | --- |
| C1 | 通过流：退出码 0；reports/ 7 份（执行体 3 + 逐步审核 3 + 终审 1）+ 工作报告；三段 audited；final_verdict=通过 | PASS | `test_audit_pass.py::test_c1_three_stages_all_audited`；手工跑一次：`reports/` = `stage1.md stage2.md stage3.md 审核1-stage1-r1.md 审核1-stage2-r1.md 审核1-stage3-r1.md 审核2-r1.md 工作报告.md`，`final_verdict=通过 audit_runs=4 audit_threads=4` |
| C2 | 独立性-类型：brief 恰 4 键；含 claims 的 state 喂进去无泄漏；审核图 invoke 入参键集合恰 `{"brief"}` | PASS | `test_independence_type.py`（三件：`normalize` 拒多键/缺键；`StepAuditState`/`FinalAuditState` 无 claims 字段；spy 抓到 invoke 入参 = `{"brief"}`） |
| C3 | 独立性-工具：读执行体报告与派活简报被拒并记 `blocked_read`；读 `inputs/` 允许 | PASS | `test_independence_tools.py`（单元前缀规则 12 条 + 图上取证：`blocked_reads` 含 `reports/执行体_stage1.md` 与 `supervisor/派活-stage1.md`，`inputs/ref-gwas.tsv` 读成功） |
| C4 | 独立性-上下文：`SELF_CLAIM_MAGIC` 在审核库 checkpoint / 主库 state / brief 快照三处 0 命中 | PASS | `test_independence_context.py::test_magic_never_leaks`（先断言标记确实写进了执行体报告，再断言三处都为 0） |
| C5 | 返工 1 轮：第 1 轮打回 2 条、第 2 轮通过；执行体收到 scope 恰这 2 条；rework.count=1；thread r1/r2；首发报告仍在 | PASS | `test_rework.py::ReworkOnceCase`（`rework.scope` 与 `projection.executor_view()["rework_scope"]` 双向比对，且 `stage1.md` 与 `stage1_r2.md` 同时存在） |
| C6 | 返工超限：连打 3 轮 → blocked、退出码 1、blockers 含 `rework_exhausted`、无通过报告 | PASS | `test_rework.py::ReworkExhaustedCase` |
| C7 | 终审 diff：缺 1 个期望产物 / 多 1 个非法文件 / 清空 1 个文件各命中；receipt_check 正确；requirement_matrix 每条有 evidence | PASS | `test_final_diff.py`（`missing`/`extra`/`empty` 三类断言 + 白名单后缀不误判） |
| C8 | 终审打回：回 target_stage → 返工 → 重审 → 再终审；final_rework=1；超 2 次 blocked | PASS | `test_final_rework.py`（两个用例：返工一轮通过；连打 3 轮 `final_rework_exhausted`） |
| C9 | 失败可见：剧本缺格 / ModelError / brief 非法 → `audit_failed`、阶段 blocked、退出码 1、不产生通过报告、错误指明 family/stage/round | PASS | `test_audit_failure.py::AuditFailureCase`（四条：缺格、ModelError、打回却空 findings、brief 命中黑名单） |
| C10 | 幂等：审核完成后写回前 CRASH_AFTER → resume 复用审核结果，audit_runs 不重复，最终 0 | PASS | `test_audit_idempotent.py`（子进程 `CRASH_AFTER=audit-post:stage1` 退 9 → resume 后 `audit_runs=4`、审核 thread=4、无重复） |
| C11 | 额度闸门：provider 非 mock → 退出码 2 且零网络 | PASS | `test_audit_failure.py::QuotaGateCase`（socket 全拦，退出 2，stderr 含"P2 不接真审核"） |

## 3. 本轮 0 次真模型调用

- 代码层：`RunContext.build()` 里有一道闸门——`provider != mock` 直接 `UsageError`（退出码 2），
  任何非 mock 的 run/resume 都跑不到节点，也就不可能发请求。
- 运行层：全部 136 个用例都在 `provider=mock` 下跑；`test_no_network.py` 与 C11 用例把 `socket.socket`
  换成"一构造就抛错"的假类后，整条流程仍然跑完（退出 0 / 退出 2 各自符合预期）。
- 证据：一次完整通跑后主 state 的 `model_calls` 里 provider 集合 = `['mock']`，
  17 条 = 主图 13 条 + 审核汇总 4 条（`audit:step` ×3、`audit:final` ×1）。

## 4. 与 P1 的接口变更（都在"必要"范围内）

| 变更 | 为什么必须改 |
| --- | --- |
| `state` v2 → v3（`audit_runs`/`rework`/`rework_history`/`final_audit`；`stage_runtime.status` 多 `audited`；`STATE_VERSION=3`，允许读 v2） | 审核台账与返工口径要有地方存；v2 存档只补默认值，不迁移 |
| `routers.after_handoff`：`done` 的出口从 `next_stage` 改为 `audit_step` | 铁律 3：审核不能绕过 |
| `validate_handoff` 对账接受 `reports/<stage>_r<n>.md` | 返工报告改名后，计划里的首发路径不该被判缺失 |
| `executor` 返工模式：`ctx.current_round`、报告名带 `_r<n>`、`projection.executor_view` 多一个 `rework_scope` | 返工范围要真的送到执行体眼前，首发报告不许被覆盖 |
| `status` 阶段状态 `done` → `audited`，并多出 `audit_round`/`last_verdict`/`final_verdict`/`rework_count`/`audit_threads`/`audit_db_*` | 验收要求"只给证据不给结论"，审核轮次与终审结论必须可查 |
| `model_calls` 增加 `audit:step` / `audit:final` 汇总条（只有哈希与槽位，token 数在 mock 下为空） | 简报要求"model_calls 增 audit:<family> 条目"；审核子图的明细留在审核库，不进主 state |
| `settings.toml` 增 `[audit]` 六项，并纳入 doctor 的"配置键已接线" | 交付目录、参考项目根、两个返工上限、findings 上限、报告体积上限都要可配 |
| 工作报告多出「审核」「偏差」两节 | 偏差条目（P2 不阻断）必须有落点 |

P1 的回归调整（只是断言跟着新行为走，功能没退化）：
`test_state_contract`（版本 3）、`test_graph_e2e`（reports 齐套 + 阶段状态 audited + 新目录）、
`test_determinism`（调用数 13 → 17，撞车检查改为按 `(node, prompt_hash)`）、`test_resume`（阶段状态 audited）、
`test_docs_lint`（纳入本文件）。

## 5. 与 P2 简报的差异（都记在这里，不搞两套并存）

1. **报告命名**：简报里黑名单写的是 `reports/执行体_*`，但 P1 的执行体报告叫 `reports/<stage_id>.md`。
   为不动 P1 的产物命名，黑名单改成更强的**前缀规则**：`reports/` 下除 `reports/工作报告*` 外一律禁读
   （既盖住 `执行体_*` 这种将来命名，也盖住历史审核报告）。理由：审核员不需要从 `reports/` 里读任何东西。
2. **C9 的"黑名单命中"**：黑名单命中本身不算审核失败（铁律 2 要求"拒 + 记 blocked_read"，见 C3）。
   C9 里用的是"brief 里带黑名单路径"——那属于契约破坏，判 `audit_failed`；另外"打回却空 findings"同样判
   `audit_failed`。
3. **`audit_runs` 不存 findings 原文**：只存路径 + 哈希 + 结论。工作报告的「偏差」节给的是"哪一轮、看哪份报告"，
   条目本体在审核报告的 findings 节里——避免把自由文本堆进 state。
4. **终审打回固定回最后一个阶段**：模型输出的 schema 只有 `verdict/findings/evidence`，没有 `target_stage`；
   P2 不擅自给模型加字段，`target_stage` 取最后一个阶段（简报也说"缺省最后阶段"）。
   回炉后由 `next_stage` 直接跳回终审，不再往后跑别的阶段。
5. **`extra` 检查依赖 `--reference`**：没给参考项目时不做"多出文件"判定（在依据里写明"跳过"），
   否则任何正常交付都会被误判成偏差。
6. **新增夹具**：除简报列的 4 个剧本外，另加 `audit_reject_loop.toml`（C6）、`audit_magic.toml`（C4）、
   `audit_final_reject.toml` / `audit_final_loop.toml`（C8）、`audit_gap.toml`（C9 缺格），
   以及 `fixtures/project/deliverable/`、`fixtures/project/reference/deliverable/`（终审 diff 的期望集来源）。
7. **`report_paths` 的键名**：简报写的是 `work_report`，P1 代码里一直是 `工作报告`（`is_finished` 靠它判断收工）。
   按"字段名以 P1 代码为准"，保留 `工作报告`；新增的三类键按简报写成 `executor:<stage>:r<n>`、
   `audit:step:<stage>:r<n>`、`audit:final:r<n>`。

## 6. 留给后面几期

- P3：门禁/interrupt/`Command(resume)`/gate 台账；"偏差升级怎么上报"的用户放行流程；审核员 prompt 裁剪档
  （现在 audit 用的是整份手册 bundle，mock 下无成本，接真模型前要先做长度实测）。
- P4：终审数值重算与 `sample_consistency`（`final_audit.numbers` 本期恒为空对象）；真管线/SLURM/marker/watch。
- 接真审核的前置条件（写死在闸门报错里）：跨 provider 决策、prompt 长度实测、单次成本记录；届时只改
  `config/models.toml` + 去掉 `RunContext.build()` 里的闸门，不动节点代码。

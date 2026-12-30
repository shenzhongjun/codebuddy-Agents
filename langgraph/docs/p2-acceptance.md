# P2 验收记录：审核子图 audit-step / audit-final（mock-first）

> 分支 `langgraph/p2`，基线是 P1 HEAD `7744313`。合并策略：不合并 master，P3 从本分支继续。
> 本文件逐条记录 C1–C11 的结果、与 P1 的接口变更、与 P2 简报的差异，以及"本轮 0 次真模型调用"的证据。
>
> **2026-12-30 二审"不通过"后按 MF-1..MF-6 整改，整改记录追加在文末「7. 审核整改」。**
> 前六节里与整改冲突的描述（黑名单只放行 `reports/工作报告*`、"自己那份 brief 例外"）以第 7 节为准。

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

## 7. 审核整改（二审"不通过"后的 MF-1..MF-6）

二审结论：不通过。六条 must-fix 全部改完，`Ran 145 tests ... OK`（比整改前多 9 个用例）。
整改仍然全程 `provider=mock`，0 次真模型调用。

### MF-1 黑名单可绕过（高）—— 已修

- 修在哪：`audit/independence.py`（新增 `normalize()`，`check_read()` 全部走它）、
  `graph/audit/nodes.py`（取证与工具调用都传 `root=项目根`）、`audit/brief.py`（`normalize(root=...)`）、
  `runtime/cli.py`（doctor 探针用同一函数、覆盖四种绕过形式）。
- 判定顺序：反斜杠转 `/` → 折叠 `//` → 去 `./` → 拒绝绝对路径/盘符/`~` → 拒绝任何 `..` →
  有项目根时 `realpath` 比对（防符号链接逃逸）、目录补尾 `/` → 再按前缀判黑名单。
- 黑名单（收紧了）：`reports/`（**只**放行 `reports/工作报告.md` 一个文件）、`supervisor/`、`workspace/`
  （含 `audit_briefs/`，连自己那份也不放行）、凭据类路径。目录本身（`reports`、`reports/`）同样拒。
- `fs.read` 对目录返回结构化拒绝（`rule=not_a_file`），不抛未捕获异常。
- 证据：`test_independence_tools.py::BlacklistUnitCase::{test_bypass_forms_are_rejected,
  test_normalize_returns_canonical_path, test_own_brief_is_no_longer_exempt,
  test_read_directory_is_structured_refusal}`；doctor 实测输出：
  `reports/ → blocked_read；reports/（带 ./） → blocked_read；reports（目录） → blocked_read；
  reports/（带 ..） → path_outside_project；supervisor/ → blocked_read；inputs/（允许） → allow`。
- 复现：`PYTHONPATH=src python -m bioinfo_team.runtime.cli doctor | grep 黑名单`

### MF-2 `fs.read` 正文不进上下文（高）—— 已修

- 修在哪：`tools/fs.py`（`_read` 返回 `content` / `truncated` / `size` / `sha256`，
  `sha256` 用**流式**对整文件算，正文只截前 4KiB）；`graph/audit/nodes.py::_tool_message`
  （把正文回灌给模型，最多 2000 字进上下文）。
- state 仍然只有 path + sha256 + 前 20 行：证据行只记 `工具 路径 → 摘要`，正文只走 prompt，不落 state。
- C4 的 0 泄漏现在完全靠黑名单（正文确实进过上下文，标记仍进不了审核库）。
- 证据：`test_independence_tools.py::ReadToolCase::test_read_returns_content_and_full_file_digest`
  （正文在、`truncated=true`、`sha256 == 整文件 sha256`）、
  `::BlacklistInGraphCase::test_inspect_sees_allowed_file_body`（模型入参里能看到 `正文（` 与 `整文件 sha256=`，
  执行体报告那条仍是 `denied`）。
- 复现：`PYTHONPATH=src python -m unittest tests.test_independence_tools -v`

### MF-3 findings 截断丢 diff 硬伤（高）—— 已修

- 修在哪：`graph/audit/nodes.py::audit_verdict`（模型 findings 按上限截断并记 `findings_dropped`；
  diff 硬伤**追加在截断之后**，永不参与截断）、`render_report`（报告里写明被截多少条）、
  `runtime/state.py`（`StepAuditState.findings_dropped`）。
- 口径：`findings_limit=20` 只约束模型 findings；清单级硬伤超出上限也全留，并在报告里注明。
- 证据：`test_final_diff.py::test_diff_findings_survive_findings_limit`（25 条模型 findings + 1 缺/1 多/1 空 →
  `findings_dropped=5`、findings 共 23 条、三条硬伤全在、报告含"另有 5 条"）。
- 复现：`PYTHONPATH=src python -m unittest tests.test_final_diff -v`

### MF-4 `--new-run` 复用旧审核（高）—— 已修

- 修在哪：`runtime/checkpointer.py`（`audit_step_thread_id(parent_thread, …)` /
  `audit_final_thread_id(parent_thread, …)`，线程名变成 `proj:<名>#<n>::step:<stage>::r<n>`）、
  `runtime/runner.py`（`RunContext.parent_thread`，`execute()` 里按本轮 thread 赋值）、
  `graph/audit/nodes.py`（`_find_run` 按 `run_id` 过滤；`AuditRun.run_id`；`merge_audit_runs` 的键加 `run_id`）。
- 效果：`--new-run` 后审核 thread 落在新命名空间里，旧结果的"已完成"判断命中不了，必须真重跑。
- 证据：`test_audit_idempotent.py::test_new_run_does_not_reuse_previous_audit`
  （第一轮 4 个 thread 原样保留，第二轮新增 4 个 `#<n>::` thread，`audit_runs` 的 `run_id` 全为本轮前缀、
  与第一轮零重叠、`checkpoint_id` 非空）。
- 复现：`PYTHONPATH=src python -m unittest tests.test_audit_idempotent -v`

### MF-5 升级无测试（中）—— 已补

- 证据：`test_audit_failure.py::AuditFailureCase::test_escalate_blocks_and_is_never_pass`
  （`audit_escalate.toml` 端到端：退出 1、`stage_runtime.status=blocked`、blocker `escalate:stage1`、
  没有 `final_audit`、没有 `工作报告.md`、有 `工作报告-未完成.md`、审核报告结论段写"升级"）。
- 复现：`PYTHONPATH=src python -m unittest tests.test_audit_failure -v`

### MF-6 测试偏弱（中）—— 已加强

- C4：改为扫**审核库里每一个 checkpoint**（`checkpointer.dump_audit_values`），不再只看每个 thread 的最新一条；
  并断言 checkpoint 数 > thread 数（证明真的在扫历史）。
  证据：`test_independence_context.py::test_magic_never_leaks`。
- C5：在**执行体被调用的那一刻**用 spy 抓 `rework_scope`（`mock.patch.object(executor_mod, "executor", …)`），
  断言第 1 次调用为空、第 2 次调用恰为那 2 条 findings，不再用最终 state 自证。
  证据：`test_rework.py::ReworkOnceCase::test_c5_one_rework`。
- C8：新增三阶段夹具 `audit_final_reject3.toml`，"最后阶段"可区分，明确断言
  `rework.stage_id == "stage3"`、只重审 stage3（`r1`/`r2`）、`stage1_r2.md`/`stage2_r2.md` 都不存在。
  证据：`test_final_rework.py::test_target_stage_is_last_stage_in_three_stage_plan`。
- `test_determinism`：**已恢复**"同一次运行里响应不许撞车"的原断言（把 e2e 剧本的逐步审核结论按阶段区分，
  使 17 条 `model_calls` 的 `response_sha256` 两两不同）；调用数断言仍为 17（主图 13 + 审核汇总 4），
  并新增 `audit:<family>` 汇总条的环境检查。
- 整改后用例数 136 → 145，全绿。

### 整改期间的接口变化（补记）

| 变化 | 说明 |
| --- | --- |
| `AuditRun.run_id` | 新增字段，值为父图 thread（`proj:<名>` 或 `proj:<名>#<n>`），用于 `--new-run` 隔离与台账过滤 |
| `StepAuditState.findings_dropped` | 新增字段，模型 findings 被上限截掉的条数 |
| `fs.read` 的 `data` | 新增 `content`/`sha256`/`size`；`truncated` 语义明确为"正文是否被 4KiB 截断" |
| `independence.check_read` 签名 | 去掉 `own_brief`（改为一律拒绝 `audit_briefs/`），新增 `root=`（真实路径判定）；`Decision` 多一个 `path` |
| `audit/brief.py::normalize` 签名 | `own_brief=` 改为 `root=`，`baseline_paths` 会被规范化后再存 |
| 新夹具 | `audit_many_findings.toml`（MF-3）、`audit_final_reject3.toml`（MF-6/C8 三阶段） |

## 8. 整改二（复验"不通过"后的 NF-1 / NF-2 / M-3）

复验结论：不通过。三条全部改完，`Ran 150 tests ... OK`（整改二前 145，新增 5 个）。
仍然全程 `provider=mock`，0 次真模型调用。

### NF-1 审核复用只认 verdict、不认 brief（高）—— 已修

- 复用判据收紧为**四项全对**：`run_id`（父图 thread 命名空间）+ `brief_sha256`（对规范化后的四键算 sha256）
  + `family` + `stage_id` + `round`；台账里 `audit_runs` 的每一条都带 `brief_sha256`，`_find_run` 五个键一起比。
- 主库身份：`run.instance`（每轮一次，`uuid4`，随 state 落盘）+ 审核存档里的 `main_instance`。
  两者不一致（主库被挪走/重建）→ 该审核 thread 直接 `drop_audit_thread` 删掉，**真重审**。
- 子图入口也加了这道闸：`run_audit()` 发现同 thread 已有 verdict 但
  brief 指纹 / 主库实例号 / run 命名空间任一不符，就先删档再 invoke，绝不会拿到上一次的"通过"。
- `doctor` 新增「审核库与主库一致（stale）」检查（`checkpointer.audit_stale_threads`）：
  审核库里凡是 `main_instance` 在主库找不到的 thread 都算 stale，有就 FAIL 并给出首个 thread。
- `state.py` 的版本不兼容提示补了一句：审核库 `<state_dir>/checkpoints_audit.sqlite` 必须与主库一起备份/重建。
- 证据：
  - `test_audit_stale.py::test_moved_main_db_does_not_reuse_audit_verdict`（审核员那条复现：
    跑 `audit_escalate` → `mv checkpoints.sqlite …bak` → 重跑：仍 exit 1、`escalate:stage1`、
    审核存档 `main_instance` 换成新实例号 = 真重审，不是复用）；
  - `::test_changed_brief_forces_reauth`（同 thread 换 brief → 旧结论作废，`brief_sha256` 换成新指纹）；
  - `::test_doctor_flags_stale_audit_threads`（挪走主库后 doctor 报 FAIL、提示 stale 4 个）。
- 复现：`PYTHONPATH=src python -m unittest tests.test_audit_stale -v`

### NF-2 run 级报告路径与残留（中）—— 已修

- 报告路径按 run 分家（首个 run 保持旧命名，免得 P1/B 回归集体改断言）：
  `审核1-<stage>-r<n>.md` → 第 2 轮起是 `审核1-<stage>-r<n>__run2.md`；
  `审核2-r<n>.md` → `审核2-r<n>__run2.md`；`工作报告.md` → `工作报告__run2.md`；
  `工作报告-未完成.md` → `工作报告-未完成__run2.md`；简报快照同理 `…_r<n>__run2.json`。
- `status` 默认看**最新一轮**（`find_thread` 取 run 序号最大的 thread），并在第一行标 `（run 2）`；
  阻断轮读到的是自己那份"未完成"报告，不会再拿上一轮的"已完成"充数。
- **边界补齐（复跑前要求）**：执行体阶段报告也按 run 分家——第 2 轮起写 `reports/<stage>__run2.md`
  （返工轮是 `reports/<stage>_r2__run2.md`），首轮保持 `reports/<stage>.md` 不动。
  `report_paths` 的 `executor:<stage>:r<n>` 由实际写出的产物路径生成，因此天然指向当前 run；
  `status` 看最新一轮，显示的也是当前 run 那份。plan 里的 `expected_artifacts` 仍是首发表述，
  对账时由 `path_policy.resolve_run_path` 映射到当前 run 名（`validate_handoff` 认三种变体、
  终审 diff 的期望集也按当前 run 解析）。
- 明确留下的边界（写在这里，不藏着）：**没有**。
  至此 `reports/` 下所有产物（阶段报告 / 审核报告 / 收工报告 / 未完成报告）与 `workspace/audit_briefs/` 快照
  都按 run 分家，`--new-run` 与 `--force` 都不会覆盖其他 run 的文件。
- 证据：`test_audit_idempotent.py::test_blocked_second_run_keeps_first_run_artifacts`
  （run1 通过 → run2 `--new-run` 终审升级阻断：`审核1-stage1-r1.md`、`工作报告.md`、`stage1.md` **三者字节级不变**；
  run2 产出 `审核1-stage1-r1__run2.md`、`工作报告-未完成__run2.md`、`stage1__run2.md`，没有 `工作报告__run2.md`；
  run2 state 的 `executor:stage1:r1` 指向 `reports/stage1__run2.md`；status 显示 `run 2` + `blocked` + 两个 run2 路径）。
- 复现：`PYTHONPATH=src python -m unittest tests.test_audit_idempotent -v`

### M-3 终审升级零用例（中低）—— 已补

- 证据：`test_audit_failure.py::test_final_escalate_blocks`（`audit_final_escalate.toml` 端到端：
  终审 verdict=升级 → exit 1、`stage_runtime.status=blocked`、blocker `escalate:final`、
  没有 `工作报告.md`、有 `工作报告-未完成.md`、审核报告结论段写"升级"）。
- 另加了 `audit_final_escalate3.toml`（与 `audit_pass` 同计划同执行、只有终审改判升级），
  供 NF-2 的第二轮用，避免派活文档内容不同触发 `ReportConflict`。
- 复现：`PYTHONPATH=src python -m unittest tests.test_audit_failure -v`

### 整改二的接口变化（补记）

| 变化 | 说明 |
| --- | --- |
| `run.instance` | `RunInfo` 新增字段：本轮主库实例号（`uuid4`），随 state 落盘；名字避开禁用键 `token` |
| `StepAuditState.main_instance` / `.run_id` | 新增两个通道，供复用判定与 stale 检测（仍不含 `executor_claims`） |
| `AuditContext.run_no` | 新增：报告路径按 run 分家 |
| `path_policy` | 新增 `done_report_path(run_no)`、`resolve_run_path(path, run_no)`；`audit_step_report_path` / `audit_final_report_path` / `blocked_report_path` / `stage_report_path` 加 `run_no` 参数 |
| `brief.write_snapshot` / `snapshot_path` | 加 `run_no`，第 2 轮起快照名带 `__run<n>` |
| `checkpointer` | 新增 `run_no_of` / `drop_audit_thread` / `audit_stale_threads`；`find_thread` 改为取最新一轮 |
| `status` | 多一列 `run_no`，首行显示 `（run n）` |
| 新夹具 | `audit_final_escalate.toml`（M-3）、`audit_final_escalate3.toml`（NF-2） |

## 9. 整改三（终局复验"不通过"后的 NF-3 / NF-6 / NF-5 / NF-7 + 两个附带项）

复验结论：不通过。六项全部改完，`Ran 159 tests ... OK`（整改三前 150，新增 9 个）。
仍然全程 `provider=mock`，0 次真模型调用。

### NF-3 阶段 ID 与 run 路径解析不一致（高）—— 已修

- `policy/paths.py`：`STAGE_ID_RE` 放宽为 `^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$`，`stage-1` 合法；
  `stage_report_path` / `audit_step_report_path` / `dispatch_path` / `resolve_run_path` 全部同一口径。
- `resolve_run_path` 现在覆盖四种组合，并且**不会重复加后缀**：
  `reports/stage-1.md` → `reports/stage-1__run2.md`；
  `reports/stage-1_r2.md` → `reports/stage-1_r2__run2.md`；
  已带 `__run2` 的原样返回；非 `reports/*.md` 原样返回。
- 终审 diff 的期望集按当前 run 解析（`audit_final_node` 里逐条 `resolve_run_path`），
  所以删掉 run1 的报告后不会误判缺件。
- 证据：`test_p2_final_fixes.py::StageIdCase`
  （`test_stage_id_with_dash_is_legal`、`test_resolve_run_path_four_combinations`、
  `test_dash_stage_run2_without_run1_files_not_missing`——删掉 run1 的
  `stage-1.md`/`审核1-stage-1-r1.md`/`审核2-r1.md`/`工作报告.md` 后跑 run2，
  `final_audit.deliverable_diff.missing == []`）。
- 复现：`PYTHONPATH=src python -m unittest tests.test_p2_final_fixes.StageIdCase -v`

### NF-6 只删/挪审核库造成反向漏检（高）—— 已修

- `checkpointer` 新增 `audit_thread_present` / `audit_threads_for` / `audit_consistency`（**双向**）：
  `stale` = 审核库有、主库没有；`missing` = 主库 `audit_runs` 有、审核库没有。
- `_find_run` 不再只看台账：台账命中但审核库里没有那条 thread → 打印明确提示并**重审**，
  更新里带 `audit_state="reaudited"`；主 state 新增 `audit_state` 通道（`ok` / `missing` / `reaudited`）。
- `status`：台账 thread 缺档时显示「审核存档：缺失（主库台账有记录、审核库找不到 thread）→ 需要重审」。
- `audit show`：存档缺失时**不再**打印「通过」「findings（无）」，改为「（审核存档缺失，需重审）」并**非零退出**。
- `doctor`：原来的单向检查换成「审核库与主库一致（双向）」，缺档即 FAIL（实测输出
  `PASS 双向一致（无 stale、无缺失）`）。
- `_recovery_hint`：补了一段，说明只挪/只删审核库会让台账指向空、必须两库一起处理或重审。
- 证据：`test_p2_final_fixes.py::AuditLedgerMissingCase`
  （`test_deleted_audit_db_is_reported_and_reaudited`：挪走审核库后 status 显示缺失、`audit show` 非零且不含
  「findings（无）」、doctor 非零且提示"找不到审核存档"；
  `test_ledger_without_audit_thread_forces_reaudit`：节点级验证 `audit_state=reaudited` 且重写台账）。
- 复现：`PYTHONPATH=src python -m unittest tests.test_p2_final_fixes.AuditLedgerMissingCase -v`

### NF-5 v2/v3 旧存档没有 run.instance（中）—— 已修

- `runner.execute()`：读档时若 `run.instance` 为空 → 生成一次并 **`graph.update_state` 立即写回**，
  之后的 resume 都复用同一个；不会每次生成新令牌（否则审核每次都会判 stale 并重审）。
- 证据：`test_p2_final_fixes.py::InstanceMigrationCase::test_missing_instance_is_migrated_once`
  （子进程崩溃注入 → 手工抹掉 `run.instance` → resume 补齐并落盘 → 再 resume 值不变 → doctor 仍
  `双向一致（无 stale、无缺失）`）。
- 复现：`PYTHONPATH=src python -m unittest tests.test_p2_final_fixes.InstanceMigrationCase -v`

### NF-7 主库重建后 run 序号回 1、残留"已完成"（中）—— 已修

- `runner.resolve_run_thread` 的序号来源从"只看线程"扩成 `max(线程, 磁盘 __run<N> 产物)`：
  主库被删但 `reports/*__run2.md` 还在时，下一轮是 run3（thread `proj:<名>#2`），绝不回到 run1。
- 新 run 启动（`on_run_start`）时，上一轮留在 `reports/` 根下的 `工作报告.md` / `工作报告-未完成.md`
  归档到 `reports/archive/run<prev>/`（只换位置、不改内容），因此 `reports/工作报告.md` 永远只代表当前 run；
  `status` 首行显示 run 号，读到的是本轮自己的报告。
- 证据：`test_p2_final_fixes.py::RunNumberingCase::test_deleted_main_db_continues_run_numbering`
  （run1 → run2 → 删主库重跑：`thread_id=proj:demo#2`、status `run 3`、
  `reports/archive/run1/工作报告.md` 与 run1 内容字节级一致、`工作报告__run3.md` 生成）。
- 复现：`PYTHONPATH=src python -m unittest tests.test_p2_final_fixes.RunNumberingCase -v`

### 附带项 1：supervisor 三件套也按 run 隔离 —— 已修

- `supervisor/需求表.md`、`计划书.md`、`派活-<stage>.md` 第 2 轮起写 `__run<N>` 版本
  （`path_policy.requirement_doc_path` / `plan_doc_path` / `dispatch_path(..., run_no)`），
  所以 `--new-run --force` 不再覆盖上一轮的派活文档，也不再触发 `ReportConflict`。
- 证据：`test_p2_final_fixes.py::SupervisorDocIsolationCase::test_supervisor_docs_are_run_scoped`。

### 附带项 2：`status.audit_threads` 改为本轮计数 —— 已修

- `status` 的 `audit_threads` 只数 `<本 thread>::` 前缀；另给 `audit_threads_total` 表示全库。
  输出形如「本轮 4 个 thread / 全库 8 个」。
- 证据：`test_p2_final_fixes.py::SupervisorDocIsolationCase::test_status_audit_threads_is_per_run`。

### 整改三的接口变化（补记）

| 变化 | 说明 |
| --- | --- |
| `STAGE_ID_RE` | 允许大写与短横（`stage-1`） |
| `path_policy.resolve_run_path` | 支持首发 / `_r<n>` / `__run<n>` / `_r<n>__run<n>` 四种，且不重复加后缀 |
| `path_policy` | 新增 `requirement_doc_path` / `plan_doc_path`；`dispatch_path` 加 `run_no` |
| `ProjectState.audit_state` | 新增通道：`ok` / `missing` / `reaudited` |
| `checkpointer` | 新增 `audit_thread_present` / `audit_threads_for` / `audit_consistency` / `all_main_values` / `artifact_run_max` |
| `status` | 新增 `audit_state`、`audit_threads_total`；`audit_threads` 改为本轮计数 |
| `audit show` | 存档缺失时非零退出并显式说明 |
| 行为 | 新 run 启动时把上一轮的收工报告归档进 `reports/archive/run<prev>/` |
| 新夹具 | `audit_stage_dash.toml`（NF-3，`stage-1`） |

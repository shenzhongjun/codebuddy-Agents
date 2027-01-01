"""executor：执行体（LLM 节点 + 工具循环，mock 下走剧本）。

循环规则（P1 固定）：
- 最多 `EXECUTOR_MAX_TURNS=8` 轮；用满即 blocked（不静默降级）；
- shell 词法/白名单拒绝发生在子进程启动前（零副作用），回灌给模型允许改命令继续；写越权/路径越权等权限拒绝仍立即停手，理由记进 self_check.deviations；
- 剧本 `raise` 的 ToolError / MissingArtifact → 记 blocker 并 blocked；ModelError → 直接抛，退出码 1；
- 结束后必须留下 `executor_claims[stage_id]`（哪怕是"没产出任何文件"的空账），
  validate_handoff 会拿它和预期产物对账，空账直接判不合格。

工具名一律从 `tools.registry.tools_for("executor")` 取，节点里不出现具体工具名（铁律 2）。
"""

from __future__ import annotations

import os
from typing import Any

from ..models.base import ModelRaised
from ..runtime import projection
from ..runtime.state import EXECUTOR_MAX_TURNS
from ..tools import registry
from . import model_turn, tool_exchange_messages, tool_result_text

MAX_FIXED_REFS = 6

STOP_RULES = (
    "tool_not_allowed",
    "unknown_arg",
    "unknown_tool",
    "write_jail",
    "report_conflict",
    "read_outside_project",
    "shell_not_allowed",
)
SHELL_RETRYABLE_DENY_PREFIXES = (
    "deny_token:", "deny_command:", "deny_flag:", "not_allowlisted:",
)
SHELL_RETRYABLE_DENY_RULES = frozenset({"deny_newline", "parse_error"})

STOP_RULE_PREFIXES = (
    "deny_",
    "not_allowlisted",
    "path_outside_project",
    "cd_outside_project",
    "secret_path",
    "script_",
    "sed_",
)

# M3 试点工具参数/业务规则拒绝发生在写盘或投递前（零副作用），回灌给模型改正后继续
PILOT_RETRYABLE_RULES = frozenset({
    "pilot_write_rule",
    "pilot_write_conflict",
    "pilot_arg_rule",
    "skill_path_rule",
    "skill_not_found",
    "job_submit_failed",
    "job_failed",
    "job_wait_timeout",
    "pilot_rscript_path",
    "pilot_script_not_approved",
    "pilot_script_not_found",
    "pilot_sbatch_flag",
})


def _should_stop(rule: str, *, tool_name: str = "") -> bool:
    if rule in PILOT_RETRYABLE_RULES:
        return False
    # shell.run 的这几类拒绝都在 subprocess 启动前触发、零副作用；允许模型改用 fs.read 或写报告。
    if tool_name == "shell.run" and (
        rule in SHELL_RETRYABLE_DENY_RULES or rule.startswith(SHELL_RETRYABLE_DENY_PREFIXES)
    ):
        return False
    return rule in STOP_RULES or rule.startswith(STOP_RULE_PREFIXES)


def _render_fixed_report(
    state: dict[str, Any],
    stage: dict[str, Any],
    results: list[tuple[str, Any]],
) -> str:
    project = state.get("project") or {}
    runtime = state.get("stage_runtime") or {}
    lines = [
        f"# {stage.get('stage_id', '')}｜{stage.get('name', '')} 只读复核报告",
        "",
        f"- 项目：{project.get('name', '')}（{project.get('type', '')}）",
        f"- 轮次：{runtime.get('round', 1)}",
        "- 性质：**只读复核**。执行体跑的是固定命令清单，不执行任何流程脚本，不写 inputs/。",
        "",
        "## 命令与输出",
        "",
        "| 命令 | 退出码 | 前几行 |",
        "| --- | --- | --- |",
    ]
    for cmd, result in results:
        entry = result.data.get("shell_log") or {}
        head = "；".join(entry.get("stdout_head") or [])[:200]
        if not entry:
            head = result.error or result.text
        exit_code = entry.get("exit_code", "-")
        lines.append(f"| `{cmd}` | {exit_code} | {head.replace('|', '/')} |")
    lines.extend([
        "",
        "## 说明",
        "",
        "本报告只证明这些文件在读权限内、数字可以当场取到；不代表分析结果被复核通过。",
        "",
    ])
    return "\n".join(lines)


def _report_paths(state: dict[str, Any], stage_id: str, round_no: int, artifacts: list[dict[str, Any]]) -> dict[str, str]:
    """把本次写出的报告登记成 `executor:<stage>:r<n>`（首发 r1、返工 r2…，互不覆盖）。"""
    paths = dict(state.get("report_paths") or {})
    for item in artifacts:
        if item.get("kind") == "报告":
            paths[f"executor:{stage_id}:r{int(round_no)}"] = str(item.get("path"))
    return paths


def _fixed_plan(state: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """真实项目只读试跑：固定命令清单（2 轮），完全不调用模型。"""
    runtime = dict(state.get("stage_runtime") or {})
    if runtime.get("status") == "blocked":
        return {}

    stage_id = str(runtime.get("stage_id", ""))
    round_no = int(runtime.get("round", 1) or 1)
    if runtime.get("status") == "rework":
        round_no += 1
    ctx.current_stage = stage_id
    ctx.current_round = round_no

    plan = state.get("plan") or {}
    stage = next(
        (item for item in (plan.get("stages") or []) if item.get("stage_id") == stage_id),
        {"stage_id": stage_id, "name": "", "baseline_refs": []},
    )
    refs = [str(ref) for ref in (stage.get("baseline_refs") or [])][:MAX_FIXED_REFS]

    commands = ["pwd"] + [f"wc -l {ref}" for ref in refs] + [f"head -n 2 {ref}" for ref in refs[:2]]

    shell_entries: list[dict[str, Any]] = []
    results: list[tuple[str, Any]] = []
    deviations: list[str] = []
    steps: list[str] = []
    for cmd in commands:
        result = registry.execute("shell.run", {"cmd": cmd}, ctx, "executor")
        results.append((cmd, result))
        if "shell_log" in result.data:
            shell_entries.append(result.data["shell_log"])
        if not result.ok:
            deviations.append(f"{cmd}:{result.rule}")
        steps.append(f"只读 {cmd} → {result.digest()[:120]}")

    content = _render_fixed_report(state, stage, results)
    write = registry.execute("reports.write", {"content": content}, ctx, "executor")
    artifacts = [write.data["artifact"]] if "artifact" in write.data else []
    blockers: list[str] = []
    if not write.ok:
        deviations.append(f"reports.write:{write.rule}")
        blockers.append(f"executor:report_failed:{write.rule}")
    steps.append(f"写报告 → {write.digest()[:120]}")

    claims = dict(state.get("executor_claims") or {})
    claims[stage_id] = {
        "abs_paths": [item["path"] for item in artifacts][:20],
        "self_check": {
            "steps": steps[:20],
            "versions": {"pipeline": "readonly-fixed", "graph": ctx.graph_version},
            "commands": [entry["cmd"] for entry in shell_entries][:20],
            "deviations": deviations[:20],
        },
        "open_issues": blockers[:20],
    }
    return {
        "stage_runtime": {
            "stage_id": stage_id,
            "round": round_no,
            "status": "blocked" if blockers else "running",
            "blockers": blockers,
        },
        "executor_claims": claims,
        "artifacts": artifacts,
        "shell_log": shell_entries,
        "blockers": blockers,
        "report_paths": _report_paths(state, stage_id, round_no, artifacts),
    }


def _pilot_try_fallback_report(
    ctx: Any,
    stage_id: str,
    round_no: int,
    pilot_cfg: Any,
    jobs_by_id: dict[str, dict[str, Any]],
    artifacts: list[dict[str, Any]],
) -> bool:
    from pathlib import Path

    from ..policy import paths as path_policy
    from ..policy import pilot as pilot_mod
    from ..tools import jobs as jobs_mod
    from ..tools import pilot as tools_pilot
    from ..tools import reports as reports_mod

    root = Path(str(ctx.project_root)).resolve()
    lines_table: list[str] = []
    for rel, exp in pilot_cfg.expected_line_map().items():
        p = (root / rel).resolve()
        try:
            p.relative_to(root)
        except ValueError:
            return False
        if not p.is_file() or p.stat().st_size == 0:
            return False
        actual = pilot_mod.count_lines(p)
        if actual != int(exp):
            return False
        lines_table.append(f"| `{rel}` | {actual} |")

    sample_file = root / "sample_info.txt"
    if not sample_file.is_file():
        return False
    expected_rows = pilot_mod.sample_rows_from_xlsx(root)
    err = tools_pilot.validate_sample_info_tsv(sample_file.read_text(encoding="utf-8"), expected_rows)
    if err:
        return False

    completed_ids: list[str] = []
    for jid in sorted(jobs_by_id):
        state_now, exit_code = jobs_mod._job_status(jid)
        if state_now == "COMPLETED" and str(exit_code or "").split(":")[0].strip() in ("0", ""):
            completed_ids.append(jid)
    if not completed_ids:
        return False

    run_no = int(getattr(ctx, "run_no", 1) or 1)
    rel_report = path_policy.stage_report_path(stage_id, round_no, run_no)
    body = (
        f"# 阶段报告：{stage_id}\n\n"
        f"- 状态：流程已完工（SLURM 作业 `{', '.join(completed_ids)}` 经 sacct 复核为 `COMPLETED`、退出码 0）。\n"
        f"- 快照脚本：`{pilot_cfg.snapshot_rel}`；`project_id={pilot_cfg.project_id}`；比较组："
        + "、".join(f"{c}/{k}" for c, k in pilot_cfg.comparisons) + "\n"
        f"- 交付目录：`{pilot_cfg.out_root}/`；样本表：`sample_info.txt`。\n"
        "- 生成说明：本报告由框架在执行体已完成投递跑数、但未在轮数预算内调用 reports.write 时，"
        "按 sacct 与磁盘实测行数自动生成。以下行数均为框架实测，后续交接对账与独立审核照常复算。\n\n"
        "| 文件 | 实测行数 |\n| --- | --- |\n" + "\n".join(lines_table) + "\n"
    )
    try:
        artifact, _skipped = reports_mod.write_text(
            root, rel_report, body, produced_by="executor", kind="报告",
            force=bool(getattr(ctx, "force", False)),
        )
    except (OSError, RuntimeError):
        return False
    artifacts.append(artifact)
    return True


def executor(state: dict[str, Any], ctx: Any) -> dict[str, Any]:
    if getattr(ctx, "executor_fixed", False):
        return _fixed_plan(state, ctx)

    runtime = dict(state.get("stage_runtime") or {})
    if runtime.get("status") == "blocked":
        return {}

    stage_id = str(runtime.get("stage_id", ""))
    round_no = int(runtime.get("round", 1) or 1)
    if runtime.get("status") == "rework":
        round_no += 1
    ctx.current_stage = stage_id
    ctx.current_round = round_no

    profile_name = str(getattr(ctx, "executor_profile", "") or "executor")
    pilot_cfg = getattr(ctx, "pilot_config", None)
    tool_specs = [
        {"name": spec.id, "description": spec.description, "params": spec.params}
        for spec in registry.tools_for(profile_name)
    ]
    view_state = dict(state)
    view_state["stage_runtime"] = {**runtime, "round": round_no, "status": "running"}
    view = projection.executor_view(view_state, pilot=pilot_cfg)

    transcript: list[dict[str, Any]] = []
    calls: list[dict[str, Any]] = []
    artifacts: list[dict[str, Any]] = []
    shell_entries: list[dict[str, Any]] = []
    jobs_by_id: dict[str, dict[str, Any]] = {
        str(j.get("job_id")): dict(j) for j in (state.get("jobs") or []) if j.get("job_id")
    }

    deviations: list[str] = []
    steps: list[str] = []
    blockers: list[str] = []
    blocked_here = False
    empty_streak = 0
    max_turns = (
        int(os.environ.get("BIOINFO_TEAM_EXECUTOR_MAX_TURNS", str(EXECUTOR_MAX_TURNS)))
        if pilot_cfg is not None else EXECUTOR_MAX_TURNS
    )

    for turn in range(1, max_turns + 1):
        turn_view = dict(view)
        turn_view["loop_turn"] = turn
        turn_view["loop_max_turns"] = max_turns
        if turn == max_turns:
            turn_view["final_turn_instruction"] = (
                "这是最后一轮工具调用：若当前阶段报告还没写出，本轮必须调用 reports.write；不要再去列目录。"
            )
            if pilot_cfg is not None:
                turn_view["final_turn_instruction"] = (
                    "这是最后一轮工具调用：若 SLURM 作业仍在跑请调 job.wait；若已有终态结果且阶段报告未写，"
                    "本轮必须调用 reports.write 写当前阶段报告（只传 content），不要再去列目录。"
                )
        response, call = model_turn(
            ctx,
            node="executor",
            slot="executor",
            view=turn_view,
            stage_id=stage_id,
            round_no=round_no,
            turn=turn,
            tools=tool_specs,
            max_tokens=(16000 if pilot_cfg is not None else None),
            extra_messages=transcript,
        )
        calls.append(call)

        if response.raise_kind:
            if response.raise_kind == "ModelError":
                raise ModelRaised("ModelError", response.raise_detail)
            blockers.append(f"{response.raise_kind.lower()}:{response.raise_detail or stage_id}")
            blocked_here = True
            break

        if not response.tool_calls:
            if pilot_cfg is not None and empty_streak < 2:
                empty_streak += 1
                transcript.append({
                    "role": "user",
                    "content": (
                        "上一轮没有调用任何工具（可能是只思考未出正文）。现在请直接发起工具调用推进下一步："
                        "写投递脚本用 workspace.write，投作业用 job.submit(script=...)，等作业用 job.wait(job_id=...)，"
                        "写阶段报告用 reports.write(content=...)。"
                    ),
                })
                continue
            break
        empty_streak = 0

        stop_now = False
        tool_texts: list[str] = []
        for item in response.tool_calls:
            name = str(item.get("name", ""))
            args = item.get("args", {}) or {}
            result = registry.execute(name, args, ctx, profile_name)
            if "shell_log" in result.data:
                shell_entries.append(result.data["shell_log"])
            if "artifact" in result.data:
                artifacts.append(result.data["artifact"])
            if isinstance(result.data.get("job"), dict):
                job_info = result.data["job"]
                jid = str(job_info.get("job_id") or "")
                if jid:
                    merged_job = {**jobs_by_id.get(jid, {}), **{k: v for k, v in job_info.items() if v not in ("", None)}}
                    jobs_by_id[jid] = merged_job
            if not result.ok:
                deviations.append(f"{name}:{result.rule}")
                if _should_stop(result.rule, tool_name=name):
                    stop_now = True
            steps.append(f"第{turn}轮 {name} → {result.digest()[:120]}")
            tool_texts.append(tool_result_text(name, result))
        transcript.extend(tool_exchange_messages(
            response, tool_texts, id_prefix=f"exec_{stage_id}_r{round_no}_t{turn}",
        ))
        if stop_now:
            break
    else:
        report_written = any(item.get("kind") == "报告" for item in artifacts)
        if not report_written:
            blockers.append(f"executor:max_turns:{stage_id}")
            blocked_here = True

    # pilot 兜底：R 流程已 COMPLETED 且交付物行数与样本表全部实测达标，但模型因做额外只读检查耗尽轮数
    # 未写阶段报告时，由框架按实测数据补写事实性报告；交接对账与独立审核照常执行，不代替审核。
    if pilot_cfg is not None and not any(item.get("kind") == "报告" for item in artifacts):
        if _pilot_try_fallback_report(ctx, stage_id, round_no, pilot_cfg, jobs_by_id, artifacts):
            max_b = f"executor:max_turns:{stage_id}"
            blockers[:] = [b for b in blockers if b != max_b]
            if not blockers:
                blocked_here = False

    claims = dict(state.get("executor_claims") or {})
    claims[stage_id] = {
        "abs_paths": [item["path"] for item in artifacts][:20],
        "self_check": {
            "steps": steps[:20],
            "versions": {"pipeline": ctx.provider, "graph": ctx.graph_version},
            "commands": [entry["cmd"] for entry in shell_entries][:20],
            "deviations": deviations[:20],
        },
        "open_issues": blockers[:20],
    }

    out = {
        "stage_runtime": {
            "stage_id": stage_id,
            "round": round_no,
            "status": "blocked" if blocked_here else "running",
            "blockers": blockers,
        },
        "executor_claims": claims,
        "artifacts": artifacts,
        "shell_log": shell_entries,
        "model_calls": calls,
        "blockers": blockers,
        "report_paths": _report_paths(state, stage_id, round_no, artifacts),
    }
    if jobs_by_id:
        out["jobs"] = list(jobs_by_id.values())
    return out

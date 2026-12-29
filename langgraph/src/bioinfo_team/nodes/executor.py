"""executor：执行体（LLM 节点 + 工具循环，mock 下走剧本）。

循环规则（P1 固定）：
- 最多 `EXECUTOR_MAX_TURNS=8` 轮；用满即 blocked（不静默降级）；
- 任一工具调用被 policy 拒绝（deny / jail / 档案不含）→ 立即停手，把理由记进 self_check.deviations；
- 剧本 `raise` 的 ToolError / MissingArtifact → 记 blocker 并 blocked；ModelError → 直接抛，退出码 1；
- 结束后必须留下 `executor_claims[stage_id]`（哪怕是"没产出任何文件"的空账），
  validate_handoff 会拿它和预期产物对账，空账直接判不合格。

工具名一律从 `tools.registry.tools_for("executor")` 取，节点里不出现具体工具名（铁律 2）。
"""

from __future__ import annotations

from typing import Any

from ..models.base import ModelRaised
from ..runtime import projection
from ..runtime.state import EXECUTOR_MAX_TURNS
from ..tools import registry
from . import model_turn

STOP_RULES = (
    "tool_not_allowed",
    "unknown_arg",
    "unknown_tool",
    "write_jail",
    "report_conflict",
    "read_outside_project",
    "shell_not_allowed",
)
STOP_RULE_PREFIXES = (
    "deny_",
    "not_allowlisted",
    "path_outside_project",
    "cd_outside_project",
    "secret_path",
    "script_",
    "sed_",
)


def _should_stop(rule: str) -> bool:
    return rule in STOP_RULES or rule.startswith(STOP_RULE_PREFIXES)


def executor(state: dict[str, Any], ctx: Any) -> dict[str, Any]:
    runtime = dict(state.get("stage_runtime") or {})
    if runtime.get("status") == "blocked":
        return {}

    stage_id = str(runtime.get("stage_id", ""))
    round_no = int(runtime.get("round", 1) or 1)
    if runtime.get("status") == "rework":
        round_no += 1
    ctx.current_stage = stage_id

    tool_specs = [
        {"name": spec.id, "description": spec.description, "params": spec.params}
        for spec in registry.tools_for("executor")
    ]
    view_state = dict(state)
    view_state["stage_runtime"] = {**runtime, "round": round_no, "status": "running"}
    view = projection.executor_view(view_state)

    transcript: list[dict[str, str]] = []
    calls: list[dict[str, Any]] = []
    artifacts: list[dict[str, Any]] = []
    shell_entries: list[dict[str, Any]] = []
    deviations: list[str] = []
    steps: list[str] = []
    blockers: list[str] = []
    blocked_here = False

    for turn in range(1, EXECUTOR_MAX_TURNS + 1):
        response, call = model_turn(
            ctx,
            node="executor",
            slot="executor",
            view=view,
            stage_id=stage_id,
            round_no=round_no,
            turn=turn,
            tools=tool_specs,
            extra_messages=transcript,
        )
        calls.append(call)

        if response.raise_kind:
            if response.raise_kind == "ModelError":
                raise ModelRaised("ModelError", response.raise_detail)
            blockers.append(f"{response.raise_kind.lower()}:{response.raise_detail or stage_id}")
            blocked_here = True
            break

        transcript.append({"role": "assistant", "content": response.text or "（仅工具调用）"})
        if not response.tool_calls:
            break

        stop_now = False
        for item in response.tool_calls:
            name = str(item.get("name", ""))
            args = item.get("args", {}) or {}
            result = registry.execute(name, args, ctx, "executor")
            if "shell_log" in result.data:
                shell_entries.append(result.data["shell_log"])
            if "artifact" in result.data:
                artifacts.append(result.data["artifact"])
            if not result.ok:
                deviations.append(f"{name}:{result.rule}")
                if _should_stop(result.rule):
                    stop_now = True
            steps.append(f"第{turn}轮 {name} → {result.digest()[:120]}")
            transcript.append({"role": "user", "content": f"工具 {name} 结果：{result.digest()}"})
        if stop_now:
            break
    else:
        blockers.append(f"executor:max_turns:{stage_id}")
        blocked_here = True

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

    return {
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
    }

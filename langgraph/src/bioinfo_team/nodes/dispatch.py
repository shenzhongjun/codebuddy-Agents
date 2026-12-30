"""dispatch / next_stage：确定性派活与推进游标。

派活只写"派发三样"（`projection.audit_brief` 恰好四键：基线路径、目标目录、检查单、项目类型），
不写执行体自述，也不写任何解释性建议 —— 那是执行体自己的事（协议 §2）。
"""

from __future__ import annotations

from typing import Any

from ..policy import paths as path_policy
from ..runtime import projection
from ..tools import reports


def render_dispatch_doc(stage: dict[str, Any], brief: dict[str, Any], round_no: int) -> str:
    lines = [
        f"# 派活：{stage['stage_id']}｜{stage.get('name', '')}（第 {round_no} 轮）",
        "",
        f"- 项目类型：{brief['project_type']}",
        f"- 目标目录：{brief['target_dir']}",
        f"- 脚本：{', '.join(stage.get('script_paths', [])) or '（无）'}",
        "",
        "## 基线路径",
        "",
    ]
    if brief["baseline_paths"]:
        lines.extend(f"- {path}" for path in brief["baseline_paths"])
    else:
        lines.append("- （无）")
    lines.extend(["", "## 检查单", ""])
    lines.extend(f"- {item}" for item in brief["step_checklist"])
    lines.extend(["", "## 预期产物", ""])
    lines.extend(f"- {item}" for item in stage.get("expected_artifacts", []) or ["（未声明）"])
    return "\n".join(lines) + "\n"


def dispatch(state: dict[str, Any], ctx: Any) -> dict[str, Any]:
    runtime = state.get("stage_runtime") or {}
    if runtime.get("status") == "blocked":
        return {}

    plan = state.get("plan") or {}
    stages = plan.get("stages") or []
    cursor = int(plan.get("cursor", 0))
    if not 0 <= cursor < len(stages):
        blockers = [f"dispatch:cursor_out_of_range:{cursor}/{len(stages)}"]
        return {
            "stage_runtime": {"stage_id": "", "round": 0, "status": "blocked", "blockers": blockers},
            "blockers": blockers,
        }

    stage = stages[cursor]
    stage_id = str(stage["stage_id"])
    round_no = 1
    if runtime.get("stage_id") == stage_id:
        round_no = max(1, int(runtime.get("round", 1)))
    ctx.current_stage = stage_id
    ctx.current_round = round_no

    brief = projection.audit_brief(state)
    rel_path = path_policy.dispatch_path(stage_id, round_no, int(getattr(ctx, "run_no", 1) or 1))
    artifact, _skipped = reports.write_text(
        ctx.project_root,
        rel_path,
        render_dispatch_doc(stage, brief, round_no),
        produced_by="dispatch",
        kind="过程物",
        force=ctx.force,
    )
    return {
        "stage_runtime": {"stage_id": stage_id, "round": round_no, "status": "running", "blockers": []},
        "artifacts": [artifact],
        "report_paths": {**(state.get("report_paths") or {}), f"派活-{stage_id}": rel_path},
    }


def next_stage(state: dict[str, Any], ctx: Any) -> dict[str, Any]:
    plan = dict(state.get("plan") or {})
    stages = plan.get("stages") or []
    runtime = state.get("stage_runtime") or {}
    rework = state.get("rework") or {}
    # 终审打回后的返工：目标阶段一旦审过，就直接回到终审，不再往后跑别的阶段
    final_rework = (
        str(rework.get("family")) == "final"
        and str(rework.get("stage_id")) == str(runtime.get("stage_id"))
    )
    if final_rework:
        plan["cursor"] = len(stages)
    else:
        plan["cursor"] = min(len(stages), int(plan.get("cursor", 0)) + 1)
    ctx.current_stage = ""
    return {"plan": plan}

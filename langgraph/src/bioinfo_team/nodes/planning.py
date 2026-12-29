"""plan_stages：把需求拆成 1..8 个阶段（LLM 节点，mock 下走剧本）。

硬限制（超限不算"继续跑"，直接进 blocked）：
- 阶段数必须 1..8；
- 每个阶段的 `script_paths` / `baseline_refs` 必须真实存在（缺文件不许靠猜补）；
- `expected_artifacts`、`checklist` 不许为空（否则 validate_handoff 无从判）。
剧本给的 JSON 本身不合法（不是 JSON）才抛 ModelError —— 那是"模型坏了"，不是"计划不合格"。
"""

from __future__ import annotations

from typing import Any

from ..models.base import ModelRaised
from ..policy import paths as path_policy
from ..runtime import projection
from ..runtime.state import MAX_STAGES
from ..tools import references, reports
from . import model_turn, parse_json_block


def _stage_error(stage: dict[str, Any], root: str, index: int) -> list[str]:
    problems: list[str] = []
    try:
        path_policy.check_stage_id(str(stage.get("stage_id", "")))
    except path_policy.JailError as exc:
        problems.append(f"stages[{index}]:{exc}")
    for key in ("script_paths", "baseline_refs"):
        missing = references.check_refs(root, [str(item) for item in stage.get(key, []) or []])[1]
        if missing:
            problems.append(f"stages[{index}].{key} 缺文件：{missing}")
    if not stage.get("expected_artifacts"):
        problems.append(f"stages[{index}].expected_artifacts 为空")
    if not stage.get("checklist"):
        problems.append(f"stages[{index}].checklist 为空")
    return problems


def render_plan_doc(plan: dict[str, Any]) -> str:
    lines = ["# 计划书", "", f"共 {len(plan['stages'])} 个阶段（max_rework=2）。", ""]
    for stage in plan["stages"]:
        lines.append(f"## {stage['stage_id']}｜{stage.get('name', '')}")
        lines.append("")
        lines.append(f"- 脚本：{', '.join(stage.get('script_paths', [])) or '（无）'}")
        lines.append(f"- 基线参考：{', '.join(stage.get('baseline_refs', [])) or '（无）'}")
        lines.append(f"- 预期产物：{', '.join(stage.get('expected_artifacts', [])) or '（无）'}")
        lines.append("- 检查单：")
        for item in stage.get("checklist", []):
            lines.append(f"  - {item}")
        lines.append("")
    return "\n".join(lines) + "\n"


def plan_stages(state: dict[str, Any], ctx: Any) -> dict[str, Any]:
    response, call = model_turn(
        ctx,
        node="plan_stages",
        slot="supervisor",
        view=projection.plan_view(state),
    )
    if response.raise_kind:
        raise ModelRaised(response.raise_kind, response.raise_detail)

    data = parse_json_block(response.text, "plan_stages")
    raw_stages = data.get("stages") if isinstance(data, dict) else None
    if not isinstance(raw_stages, list):
        raise ModelRaised("ModelError", "plan_stages 的响应缺少 stages 列表")

    problems: list[str] = []
    if not 1 <= len(raw_stages) <= MAX_STAGES:
        problems.append(f"阶段数 {len(raw_stages)} 超出 1..{MAX_STAGES}")
    stages: list[dict[str, Any]] = []
    for index, stage in enumerate(raw_stages):
        if not isinstance(stage, dict):
            problems.append(f"stages[{index}] 不是对象")
            continue
        problems.extend(_stage_error(stage, str(ctx.project_root), index))
        stages.append(
            {
                "stage_id": str(stage.get("stage_id", "")),
                "name": str(stage.get("name", "")),
                "baseline_refs": [str(item) for item in stage.get("baseline_refs", []) or []],
                "script_paths": [str(item) for item in stage.get("script_paths", []) or []],
                "expected_artifacts": [str(item) for item in stage.get("expected_artifacts", []) or []],
                "checklist": [str(item) for item in stage.get("checklist", []) or []],
            }
        )

    if problems:
        blockers = [f"plan:{item}" for item in problems]
        return {
            "plan": {"stages": stages, "cursor": 0},
            "stage_runtime": {"stage_id": "", "round": 0, "status": "blocked", "blockers": blockers},
            "blockers": blockers,
            "model_calls": [call],
        }

    plan = {"stages": stages, "cursor": 0}
    rel_path = path_policy.PLAN_DOC
    artifact, _skipped = reports.write_text(
        ctx.project_root,
        rel_path,
        render_plan_doc(plan),
        produced_by="plan_stages",
        kind="过程物",
        force=ctx.force,
    )
    return {
        "plan": plan,
        "artifacts": [artifact],
        "model_calls": [call],
        "report_paths": {"计划书": rel_path},
    }

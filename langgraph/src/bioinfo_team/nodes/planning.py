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
from ..runtime.state import max_stages_limit
from ..tools import references, reports
from . import model_json_turn


def _valid_stage_id(stage: dict[str, Any]) -> bool:
    try:
        path_policy.check_stage_id(str(stage.get("stage_id", "")))
    except path_policy.JailError:
        return False
    return True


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
    data, calls = model_json_turn(
        ctx,
        node="plan_stages",
        slot="supervisor",
        view=projection.plan_view(state, getattr(ctx, "candidate_refs", None)),
        retries=ctx.json_retries,
    )
    raw_stages = data.get("stages") if isinstance(data, dict) else None
    if not isinstance(raw_stages, list):
        raise ModelRaised("ModelError", "plan_stages 的响应缺少 stages 列表")

    problems: list[str] = []
    limit = max_stages_limit()
    if not 1 <= len(raw_stages) <= limit:
        problems.append(f"阶段数 {len(raw_stages)} 超出 1..{limit}")
    fixed = bool(getattr(ctx, "executor_fixed", False))
    stages: list[dict[str, Any]] = []
    for index, stage in enumerate(raw_stages):
        if not isinstance(stage, dict):
            problems.append(f"stages[{index}] 不是对象")
            continue
        stage = dict(stage)
        # 固定只读执行体（M0）只会写 reports/<stage_id>.md；模型若编别的产物路径，
        # 交接对账必然对不上并空转返工，所以在这里统一规范化。stage_id 非法的情形
        # 交给下面的 _stage_error 判 blocked，不拿非法 id 生成路径。
        if fixed and _valid_stage_id(stage):
            sid = str(stage.get("stage_id", ""))
            stage["script_paths"] = []
            stage["expected_artifacts"] = [path_policy.stage_report_path(sid)]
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
            "model_calls": calls,
        }

    plan = {"stages": stages, "cursor": 0}
    rel_path = path_policy.plan_doc_path(int(getattr(ctx, "run_no", 1) or 1))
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
        "model_calls": calls,
        "report_paths": {**(state.get("report_paths") or {}), "计划书": rel_path},
    }

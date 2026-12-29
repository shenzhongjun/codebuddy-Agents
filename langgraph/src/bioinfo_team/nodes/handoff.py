"""validate_handoff：确定性对账（预期产物 ↔ 实际产物 + 执行体自述）。

判定顺序：
1. 计划阶段就已 blocked → 透传空更新，路由直接去 mark_blocked；
2. 预期产物全部落地、且 `executor_claims[stage_id]` 非空 → status=done，交给审核；
3. 有缺口且 round < max_rework(=2) → status=rework，带 missing 回炉执行体；
4. 有缺口且 round >= 2 → status=blocked，缺口写进 blockers（退出码随后变 1）。

P2：返工轮的报告名是 `reports/<stage>_r<n>.md`（首发报告不覆盖），所以对账时两种名都认。
"""

from __future__ import annotations

from typing import Any

from ..policy import paths as path_policy
from ..runtime.state import MAX_REWORK


def _expected_variants(stage_id: str, path: str, round_no: int, run_no: int = 1) -> list[str]:
    """计划里写的是首发路径；返工轮认 `_r<n>`，第 2 轮起的 run 认 `__run<n>`（NF-2 边界）。"""
    variants = [path]
    try:
        base = path_policy.stage_report_path(stage_id)
        if path == base:
            variants.append(path_policy.stage_report_path(stage_id, round_no, run_no))
            variants.append(path_policy.stage_report_path(stage_id, 1, run_no))
    except path_policy.JailError:
        pass
    return variants


def validate_handoff(state: dict[str, Any], ctx: Any) -> dict[str, Any]:
    runtime = dict(state.get("stage_runtime") or {})
    if runtime.get("status") == "blocked":
        return {}

    stage_id = str(runtime.get("stage_id", ""))
    round_no = int(runtime.get("round", 1) or 1)
    run_no = int(getattr(ctx, "run_no", 1) or 1)
    plan = state.get("plan") or {}
    stages = plan.get("stages") or []
    stage = next((item for item in stages if item.get("stage_id") == stage_id), None)
    expected = list((stage or {}).get("expected_artifacts", []))

    produced = {
        item["path"]
        for item in (state.get("artifacts") or [])
        if item.get("produced_by") == "executor"
    }
    missing = [
        path for path in expected
        if not any(variant in produced for variant in _expected_variants(stage_id, path, round_no, run_no))
    ]

    claims = state.get("executor_claims") or {}
    claim = claims.get(stage_id)
    claim_issues: list[str] = []
    if not claim:
        claim_issues.append(f"claims:empty:{stage_id}")
    elif not claim.get("abs_paths"):
        claim_issues.append(f"claims:no_paths:{stage_id}")

    issues = missing + claim_issues
    ok = not issues
    if ok:
        status = "done"
        stage_blockers: list[str] = []
    elif round_no < MAX_REWORK:
        status = "rework"
        stage_blockers = []
    else:
        status = "blocked"
        stage_blockers = issues

    return {
        "handoff_checks": [
            {"stage_id": stage_id, "round": round_no, "ok": ok, "missing": issues}
        ],
        "stage_runtime": {
            "stage_id": stage_id,
            "round": round_no,
            "status": status,
            "blockers": stage_blockers,
        },
        "blockers": stage_blockers,
    }

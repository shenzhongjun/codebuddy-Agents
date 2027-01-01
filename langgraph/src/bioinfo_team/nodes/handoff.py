"""validate_handoff：确定性对账（预期产物 ↔ 实际产物 + 执行体自述）。

判定顺序：
1. 计划阶段就已 blocked → 透传空更新，路由直接去 mark_blocked；
2. 预期产物全部落地、且 `executor_claims[stage_id]` 非空 → status=done，交给审核；
3. 有缺口且 round < max_rework(=2) → status=rework，带 missing 回炉执行体；
4. 有缺口且 round >= 2 → status=blocked，缺口写进 blockers（退出码随后变 1）。

P2：返工轮的报告名是 `reports/<stage>_r<n>.md`（首发报告不覆盖），所以对账时两种名都认。
M3 pilot：以磁盘真实非空文件为准（管线直接写出的结果不靠 reports.write 记账），
并核对 `pilot.expected_lines` 基线行数；`claims.abs_paths` 由框架按实测落地文件回填绝对路径。
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from ..policy import paths as path_policy
from ..policy import pilot as pilot_mod
from ..runtime.state import MAX_REWORK


def _expected_variants(stage_id: str, path: str, round_no: int, run_no: int = 1) -> list[str]:
    """计划里写的是首发路径；返工轮认 `_r<n>`，第 2 轮起的 run 认 `__run<n>`（NF-2 边界）。"""
    variants = [path]
    try:
        base = path_policy.stage_report_path(stage_id)
        if path == base:
            variants.append(path_policy.stage_report_path(stage_id, round_no, run_no))
            variants.append(path_policy.stage_report_path(stage_id, 1, run_no))
            for alt in (
                f"reports/{stage_id}_r{round_no}.md",
                f"reports/{stage_id}_r{round_no}__run{run_no}.md",
            ):
                if alt not in variants:
                    variants.append(alt)
    except path_policy.JailError:
        pass
    return variants


def _nonempty_file(root: Path, rel: str) -> Path | None:
    target = (root / rel).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return None
    if target.is_file() and target.stat().st_size > 0:
        return target
    return None


def _pilot_validate_handoff(state: dict[str, Any], ctx: Any, pilot_cfg) -> dict[str, Any]:
    runtime = dict(state.get("stage_runtime") or {})
    stage_id = str(runtime.get("stage_id", ""))
    round_no = int(runtime.get("round", 1) or 1)
    run_no = int(getattr(ctx, "run_no", 1) or 1)
    root = Path(ctx.project_root).resolve()

    plan = state.get("plan") or {}
    stages = plan.get("stages") or []
    stage = next((item for item in stages if item.get("stage_id") == stage_id), None)
    expected = list((stage or {}).get("expected_artifacts", []))
    if path_policy.stage_report_path(stage_id) not in expected:
        expected.append(path_policy.stage_report_path(stage_id))

    missing: list[str] = []
    verified: dict[str, dict[str, Any]] = {}
    for rel in expected:
        found_target = None
        for variant in _expected_variants(stage_id, rel, round_no, run_no):
            found_target = _nonempty_file(root, variant)
            if found_target is not None:
                rel = Path(variant).as_posix()
                break
        if found_target is None:
            missing.append(rel)
        else:
            data = found_target.read_bytes()
            verified[rel] = {
                "path": rel,
                "sha256": hashlib.sha256(data).hexdigest(),
                "size": len(data),
                "produced_by": "executor",
                "kind": "报告" if rel.startswith("reports/") else "交付",
            }

    # 基线行数核对（如 DMPs/DMRs/QC 行数与已知正确结果不一致 → 确定性打回重审/返工）
    for line_rel, exp_lines in pilot_cfg.expected_line_map().items():
        target = _nonempty_file(root, line_rel)
        if target is None:
            if line_rel not in missing:
                missing.append(line_rel)
            continue
        actual_lines = pilot_mod.count_lines(target)
        if actual_lines != int(exp_lines):
            tag = f"{line_rel}（行数 {actual_lines} != 基线 {exp_lines}）"
            if line_rel not in missing:
                missing.append(tag)

    claims = {k: dict(v) for k, v in (state.get("executor_claims") or {}).items()}
    claim = dict(claims.get(stage_id) or {})
    claim_issues: list[str] = []
    if not claim:
        claim_issues.append(f"claims:empty:{stage_id}")
    else:
        claim["abs_paths"] = [str((root / rel).resolve()) for rel in verified][:20]
        claims[stage_id] = claim
        if not claim["abs_paths"]:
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
        "artifacts": list(verified.values()),
        "executor_claims": claims,
        "blockers": stage_blockers,
    }


def validate_handoff(state: dict[str, Any], ctx: Any) -> dict[str, Any]:
    runtime = dict(state.get("stage_runtime") or {})
    if runtime.get("status") == "blocked":
        return {}

    pilot_cfg = getattr(ctx, "pilot_config", None)
    if pilot_cfg is not None:
        return _pilot_validate_handoff(state, ctx, pilot_cfg)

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

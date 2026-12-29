"""四个投影函数：拼 prompt 的唯一入口（铁律 1 的落地点）。

约定：
- 这四个函数**只产出结构化视图**（dict），不产出 system prompt；system prompt 只能来自
  `prompts.assemble` 的 bundle（节点里通过 ctx.system_prompt(role) 取）。
- 视图里只放相对路径，绝不放绝对路径 —— 同一份输入换目录重跑，prompt 哈希必须不变。
- `audit_brief` 恰好四个键，且物理上不可能塞进 `executor_claims`：它只从 plan/stage_runtime
  读，函数体内没有任何对 `executor_claims` 的引用（有单测断言键集合）。

P1 只实现"写"这一侧：audit_brief 不被任何节点使用（P2 审核子图才接）。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .state import ProjectState

AUDIT_BRIEF_KEYS = ("baseline_paths", "target_dir", "step_checklist", "project_type")


def render(view: dict[str, Any]) -> str:
    """把视图渲染成给模型看的文本：键排序 + 紧凑 JSON，保证字节稳定。"""
    return json.dumps(view, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _inputs(project_root: str) -> list[str]:
    """项目 inputs/ 下的相对路径清单（排序后取前 40 个，避免超长）。"""
    root = Path(project_root) / "inputs"
    if not root.is_dir():
        return []
    paths = sorted(
        str(path.relative_to(project_root)).replace("\\", "/")
        for path in root.rglob("*")
        if path.is_file()
    )
    return paths[:40]


def requirement_view(state: ProjectState) -> dict[str, Any]:
    project = state.get("project") or {}
    return {
        "project_name": project.get("name", ""),
        "project_type": project.get("type", ""),
        "inputs": _inputs(project.get("root", "")),
    }


def plan_view(state: ProjectState) -> dict[str, Any]:
    requirement = state.get("requirement") or {}
    project = state.get("project") or {}
    return {
        "project_name": project.get("name", ""),
        "project_type": project.get("type", ""),
        "inputs": _inputs(project.get("root", "")),
        "requirement_items": requirement.get("items", []),
        "ambiguities": requirement.get("ambiguities", []),
        "max_stages": 8,
        "max_rework": 2,
    }


def executor_view(state: ProjectState) -> dict[str, Any]:
    plan = state.get("plan") or {}
    stages = plan.get("stages") or []
    cursor = int(plan.get("cursor", 0))
    stage = stages[cursor] if 0 <= cursor < len(stages) else {}
    runtime = state.get("stage_runtime") or {}
    checks = state.get("handoff_checks") or []
    prior_missing = checks[-1]["missing"] if checks and not checks[-1]["ok"] else []
    return {
        "stage_id": runtime.get("stage_id", stage.get("stage_id", "")),
        "round": runtime.get("round", 1),
        "target_dir": "reports/",
        "baseline_refs": stage.get("baseline_refs", []),
        "script_paths": stage.get("script_paths", []),
        "expected_artifacts": stage.get("expected_artifacts", []),
        "checklist": stage.get("checklist", []),
        "prior_missing": prior_missing,
    }


def audit_brief(state: ProjectState) -> dict[str, Any]:
    """审核子图的唯一输入：恰好四个键，不含 claims、不含执行体自述。"""
    plan = state.get("plan") or {}
    stages = plan.get("stages") or []
    cursor = int(plan.get("cursor", 0))
    stage = stages[cursor] if 0 <= cursor < len(stages) else {}
    project = state.get("project") or {}
    return {
        "baseline_paths": list(stage.get("baseline_refs", [])),
        "target_dir": "reports/",
        "step_checklist": list(stage.get("checklist", [])),
        "project_type": project.get("type", ""),
    }

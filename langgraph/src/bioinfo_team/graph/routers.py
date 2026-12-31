"""条件路由：只读 state，不调模型、不写盘。

四个判定：
- `after_handoff`：done → 交给审核（audit_step）；rework → 回执行体（带 missing）；blocked → 收阻断报告；
- `after_step_audit`：audited → 下一阶段；rework → 回执行体返工；blocked → 收阻断报告；
- `after_next_stage`：游标还没到末尾 → 继续派活；否则 → 终审；
- `after_final_audit`：audited → 写工作报告；rework → 回目标阶段返工；blocked → 收阻断报告。

三条铁律在这里兜底：审核"打回"绝不当通过；"升级"一定是 blocked；没有跳过审核的出口。
"""

from __future__ import annotations

from typing import Any

from ..audit.verdict import PASS_VERDICTS
from ..runtime.state import blocked_reasons


def _gate_rejected(state: dict[str, Any]) -> bool:
    return any(str(code).startswith("gate_rejected:") for code in blocked_reasons(state))


def after_requirement_gate(state: dict[str, Any]) -> str:
    """`需求口径` 门禁后：拒绝 → mark_blocked；revise 仍有剩余歧义 → 回本门禁再问；否则去 `疑点` 门禁。"""
    if _gate_rejected(state):
        return "mark_blocked"
    rec = next(
        (g for g in (state.get("gates") or []) if g.get("gate_id") == "gate:需求口径"),
        None,
    )
    if rec and rec.get("answer") == "revise" and ((state.get("requirement") or {}).get("ambiguities")):
        return "requirement_gate"
    return "doubt_gate"


def after_doubt_gate(state: dict[str, Any]) -> str:
    """`疑点` 门禁后：拒绝 → mark_blocked；还有待处理疑点 → 再进本门禁；否则去规划。"""
    if _gate_rejected(state):
        return "mark_blocked"
    has_more = any(
        isinstance(item, dict) and item.get("kind") == "疑点"
        for item in (state.get("gate_requests") or [])
    )
    return "doubt_gate" if has_more else "plan_stages"


def _status(state: dict[str, Any]) -> str:
    return str((state.get("stage_runtime") or {}).get("status", ""))


def _last_verdict(state: dict[str, Any], family: str) -> str:
    runs = [item for item in (state.get("audit_runs") or []) if str(item.get("family")) == family]
    return str(runs[-1].get("verdict", "")) if runs else ""


def after_handoff(state: dict[str, Any]) -> str:
    status = _status(state)
    if status == "done":
        return "audit_step"
    if status == "rework":
        return "executor"
    return "mark_blocked"


def after_step_audit(state: dict[str, Any]) -> str:
    status = _status(state)
    if status == "audited":
        return "next_stage"
    if status == "rework":
        return "executor"
    if status == "blocked":
        return "mark_blocked"
    # 审核没留下可用结论（既没 audited 也没 blocked）→ 不许当通过
    return "mark_blocked"


def after_next_stage(state: dict[str, Any]) -> str:
    plan = state.get("plan") or {}
    stages = plan.get("stages") or []
    cursor = int(plan.get("cursor", 0))
    return "dispatch" if cursor < len(stages) else "audit_final"


def after_final_audit(state: dict[str, Any]) -> str:
    status = _status(state)
    verdict = _last_verdict(state, "final")
    if status == "audited" and verdict in PASS_VERDICTS:
        return "write_report"
    if status == "rework":
        return "executor"
    return "mark_blocked"

"""条件路由：只读 state，不调模型、不写盘。

两个判定：
- `after_handoff`：done → 下一阶段；rework → 回执行体（带 missing）；blocked → 收阻断报告；
- `after_next_stage`：游标还没到末尾 → 继续派活；否则 → 写工作报告收工。
"""

from __future__ import annotations

from typing import Any


def after_handoff(state: dict[str, Any]) -> str:
    status = str((state.get("stage_runtime") or {}).get("status", ""))
    if status == "done":
        return "next_stage"
    if status == "rework":
        return "executor"
    return "mark_blocked"


def after_next_stage(state: dict[str, Any]) -> str:
    plan = state.get("plan") or {}
    stages = plan.get("stages") or []
    cursor = int(plan.get("cursor", 0))
    return "dispatch" if cursor < len(stages) else "write_report"

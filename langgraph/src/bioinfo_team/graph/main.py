"""真实主图装配（P1 执行体闭环 + P2 审核子图）。

结构（与 `graph --mermaid` 输出一致，声明在 graph/registry.py）：

    START → on_run_start → requirement_parse → requirement_gate
              ├ 拒绝/超限 → mark_blocked → END
              ├ revise 仍有剩余歧义 → requirement_gate（再问）
              └ 放行 → doubt_gate（显式疑点 gate_requests 才 interrupt，无则直通）→ plan_stages
          plan_stages → dispatch
          → executor → validate_handoff
              ├ rework（round<2）→ executor
              ├ blocked（round>=2）→ mark_blocked → END
              └ done → audit_step
          audit_step ─ 通过/偏差 → next_stage
                     ├ 打回（未超限）→ executor
                     └ 升级/超限/审核失败 → mark_blocked → END
          next_stage ─ cursor<N → dispatch
                     └ cursor>=N → audit_final
          audit_final ─ 通过/偏差 → write_report → END
                      ├ 打回（未超限）→ executor（回 target_stage）
                      └ 升级/超限/审核失败 → mark_blocked → END

每个节点外面套一层 `_guard`：跑完立刻做状态契约校验（单字段 <=16KiB、无禁用键），
再判断要不要按 `BIOINFO_TEAM_CRASH_AFTER` 注入崩溃（`os._exit(9)`，用于 B2/C10 续跑验收）。

`mermaid()` / `graph_spec()` 不依赖 langgraph，没装依赖也能看结构；`build_graph()` 才导入。
"""

from __future__ import annotations

import importlib
import os
import sys
from typing import Any

from . import registry
from . import routers
from ..runtime.state import ProjectState, check_state


def _load(import_path: str):
    module_name, _, func_name = import_path.partition(":")
    module = importlib.import_module(module_name)
    return getattr(module, func_name)


def _stage_id(state: dict[str, Any]) -> str:
    return str((state.get("stage_runtime") or {}).get("stage_id", ""))


def _maybe_crash(name: str, state: dict[str, Any], ctx: Any) -> None:
    spec = getattr(ctx, "crash_after", None)
    if not spec:
        return
    node_name, _, target = str(spec).partition(":")
    if node_name != name:
        return
    if target.startswith("#"):
        try:
            wanted = int(target[1:])
        except ValueError:
            return
        if ctx.bump(name) != wanted:
            return
    else:
        if target != _stage_id(state):
            return
    sys.stderr.write(f"[crash-inject] {name}:{target} 之后按 BIOINFO_TEAM_CRASH_AFTER 退出（os._exit(9)）\n")
    sys.stderr.flush()
    os._exit(9)


def _guard(name: str, fn, ctx: Any):
    def node(state: dict[str, Any], config=None) -> dict[str, Any]:
        update = fn(state, ctx) or {}
        merged = dict(state)
        merged.update(update)
        check_state(merged)
        _maybe_crash(name, merged, ctx)
        return update

    node.__name__ = name
    return node


def mermaid() -> str:
    return registry.mermaid()


def audit_mermaid() -> str:
    return registry.audit_mermaid()


def graph_spec() -> dict[str, Any]:
    return {
        "graph_version": registry.GRAPH_VERSION,
        "nodes": [
            {"name": name, "path": path, "kind": kind}
            for name, (path, kind) in registry.NODES.items()
        ],
        "edges": [{"from": s, "to": d, "condition": c} for s, d, c in registry.EDGES],
        "conditional_edges": [
            {"from": s, "to": d, "condition": c} for s, d, c in registry.CONDITIONAL_EDGES
        ],
        "subgraphs": [
            {"name": name, "label": label, "nodes": nodes, "thread": thread}
            for name, (label, nodes, thread) in registry.SUBGRAPHS.items()
        ],
    }


def build_graph(*, ctx: Any = None, checkpointer: Any = None) -> Any:
    """装配并编译主图。`ctx` 缺省时用未绑定上下文（只够看图，跑节点会明确报错）。"""
    try:
        from langgraph.graph import END, START, StateGraph
    except ImportError as exc:  # pragma: no cover - 沙箱内无依赖时的显式报错
        raise RuntimeError(
            "缺少 langgraph 依赖：`graph --mermaid` 不需要它，但 build_graph 需要。"
            "请按 README 在本地环境安装。"
        ) from exc

    if ctx is None:
        from ..runtime.runner import RunContext

        ctx = RunContext.unbound()

    builder = StateGraph(ProjectState)
    for name, (import_path, _kind) in registry.NODES.items():
        builder.add_node(name, _guard(name, _load(import_path), ctx))

    builder.add_edge(START, registry.START_NODE)
    builder.add_edge("on_run_start", "requirement_parse")
    builder.add_edge("requirement_parse", "requirement_gate")
    builder.add_conditional_edges(
        "requirement_gate",
        routers.after_requirement_gate,
        {
            "doubt_gate": "doubt_gate",
            "requirement_gate": "requirement_gate",
            "mark_blocked": "mark_blocked",
        },
    )
    builder.add_conditional_edges(
        "doubt_gate",
        routers.after_doubt_gate,
        {
            "plan_stages": "plan_stages",
            "doubt_gate": "doubt_gate",
            "mark_blocked": "mark_blocked",
        },
    )
    builder.add_edge("plan_stages", "dispatch")
    builder.add_edge("dispatch", "executor")
    builder.add_edge("executor", "validate_handoff")
    builder.add_conditional_edges(
        "validate_handoff",
        routers.after_handoff,
        {"audit_step": "audit_step", "executor": "executor", "mark_blocked": "mark_blocked"},
    )
    builder.add_conditional_edges(
        "audit_step",
        routers.after_step_audit,
        {"next_stage": "next_stage", "executor": "executor", "mark_blocked": "mark_blocked"},
    )
    builder.add_conditional_edges(
        "next_stage",
        routers.after_next_stage,
        {"dispatch": "dispatch", "audit_final": "audit_final"},
    )
    builder.add_conditional_edges(
        "audit_final",
        routers.after_final_audit,
        {"write_report": "write_report", "executor": "executor", "mark_blocked": "mark_blocked"},
    )
    builder.add_edge("write_report", END)
    builder.add_edge("mark_blocked", END)
    return builder.compile(checkpointer=checkpointer)

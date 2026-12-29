"""终审子图装配：START → open_brief → inspect → diff → verdict → write_audit_report → END。

比逐步审核多插一个确定性的 `diff` 节点（清单级交付差异 + 回执核对 + 需求覆盖矩阵），
结论节点拿到 diff 之后再下判断；报告里多出"交付清单差异"与"需求覆盖矩阵"两张表。
"""

from __future__ import annotations

from typing import Any

from ...runtime.state import FinalAuditState
from . import nodes


def build_final_graph(cfg: nodes.AuditContext, saver: Any = None) -> Any:
    try:
        from langgraph.graph import END, START, StateGraph
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("缺少 langgraph 依赖：审核子图需要 langgraph 才能编译") from exc

    builder = StateGraph(FinalAuditState)
    builder.add_node("open_brief", nodes.bind(nodes.open_brief, cfg))
    builder.add_node("inspect", nodes.bind(nodes.inspect, cfg))
    builder.add_node("diff", nodes.bind(nodes.compute_diff, cfg))
    builder.add_node("verdict", nodes.bind(nodes.audit_verdict, cfg))
    builder.add_node("write_audit_report", nodes.bind(nodes.write_audit_report, cfg))

    builder.add_edge(START, "open_brief")
    builder.add_edge("open_brief", "inspect")
    builder.add_edge("inspect", "diff")
    builder.add_edge("diff", "verdict")
    builder.add_edge("verdict", "write_audit_report")
    builder.add_edge("write_audit_report", END)
    return builder.compile(checkpointer=saver)

"""逐步审核子图装配：START → open_brief → inspect → verdict → write_audit_report → END。

四个节点里只有 `inspect` 与 `verdict` 会调模型；`open_brief` 与 `write_audit_report` 是确定性节点
（简报校验/落盘、报告五段式落盘），所以"报告长什么样"不完全取决于模型。

子图用**审核库自己的 saver** 编译（独立性锁 3），与主图不共库、不共事务。
"""

from __future__ import annotations

from typing import Any

from ...runtime.state import StepAuditState
from . import nodes


def build_step_graph(cfg: nodes.AuditContext, saver: Any = None) -> Any:
    try:
        from langgraph.graph import END, START, StateGraph
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("缺少 langgraph 依赖：审核子图需要 langgraph 才能编译") from exc

    builder = StateGraph(StepAuditState)
    builder.add_node("open_brief", nodes.bind(nodes.open_brief, cfg))
    builder.add_node("inspect", nodes.bind(nodes.inspect, cfg))
    builder.add_node("verdict", nodes.bind(nodes.audit_verdict, cfg))
    builder.add_node("write_audit_report", nodes.bind(nodes.write_audit_report, cfg))

    builder.add_edge(START, "open_brief")
    builder.add_edge("open_brief", "inspect")
    builder.add_edge("inspect", "verdict")
    builder.add_edge("verdict", "write_audit_report")
    builder.add_edge("write_audit_report", END)
    return builder.compile(checkpointer=saver)

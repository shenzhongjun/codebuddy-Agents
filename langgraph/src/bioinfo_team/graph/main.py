"""占位最小图（P0 只用来"看得见图结构"）。

P0 不建业务节点：这里只有 start → noop → end 三个确定性方框。
P1 起在 `registry.py` 里按阶段注册真实节点，本文件的 `NODES`/`EDGES` 才逐步长出来。

`mermaid()` 不依赖 langgraph（沙箱里没装依赖也能看结构）；
`build_graph()` 才导入 langgraph，供 `langgraph dev` 与 P1 之后使用。
"""

from __future__ import annotations

from typing import Any

# (节点名, 性质说明, 是否 LLM 节点)
# 注意：出口节点不用 `end` 作名字——mermaid 里 end 是关键字，会把图渲染坏。
NODES: list[tuple[str, str, bool]] = [
    ("start", "确定性：入口", False),
    ("noop", "确定性：占位（P1 起替换为 on_run_start）", False),
    ("finish", "确定性：出口", False),
]

EDGES: list[tuple[str, str, str]] = [
    ("start", "noop", "固定边"),
    ("noop", "finish", "固定边"),
]


def mermaid() -> str:
    lines = ["flowchart TD"]
    for name, kind, is_llm in NODES:
        shape_open, shape_close = ("(", ")") if is_llm else ("[", "]")
        lines.append(f'    {name}{shape_open}"{name}<br/>{kind}"{shape_close}')
    for src, dst, label in EDGES:
        lines.append(f"    {src} -->|{label}| {dst}")
    return "\n".join(lines) + "\n"


def graph_spec() -> dict[str, Any]:
    return {
        "nodes": [{"name": n, "kind": k, "llm": llm} for n, k, llm in NODES],
        "edges": [{"from": s, "to": d, "condition": c} for s, d, c in EDGES],
    }


def build_graph(*, checkpointer: Any = None) -> Any:
    """构建占位图。需要 langgraph 已安装（P0-01 本地环境）。"""
    try:
        from langgraph.graph import END, START, StateGraph
    except ImportError as exc:  # pragma: no cover - 沙箱内无依赖时的显式报错
        raise RuntimeError(
            "缺少 langgraph 依赖：`graph --mermaid` 不需要它，但 build_graph 需要。"
            "请按 P0-01 在 lgteam 环境里安装（见 pyproject.toml）。"
        ) from exc

    from bioinfo_team.runtime.state import ProjectState

    def _noop(state: ProjectState) -> dict[str, Any]:
        return {}

    builder = StateGraph(ProjectState)
    builder.add_node("noop", _noop)
    builder.add_edge(START, "noop")
    builder.add_edge("noop", END)
    return builder.compile(checkpointer=checkpointer)

"""节点注册表：名字 → 可导入路径 + 性质；外加真实主图的边。

约定：注册表只登记"名字 → 可导入路径 + 性质（LLM/确定性）"，不写 prompt、不拼手册。
`graph --mermaid` 与 `doctor` 都从这里读，保证"看到的图"和"跑的图"是同一份声明。

P1 只有这一条主图（审核子图、门禁、终审 diff 都在 P2/P3）。
"""

from __future__ import annotations

GRAPH_VERSION = "p1-mock-closed-loop"

# 名字 → (可导入路径, 性质)
NODES: dict[str, tuple[str, str]] = {
    "on_run_start": ("bioinfo_team.nodes.start:on_run_start", "确定性"),
    "requirement_parse": ("bioinfo_team.nodes.requirement:requirement_parse", "LLM"),
    "plan_stages": ("bioinfo_team.nodes.planning:plan_stages", "LLM"),
    "dispatch": ("bioinfo_team.nodes.dispatch:dispatch", "确定性"),
    "executor": ("bioinfo_team.nodes.executor:executor", "LLM"),
    "validate_handoff": ("bioinfo_team.nodes.handoff:validate_handoff", "确定性"),
    "next_stage": ("bioinfo_team.nodes.dispatch:next_stage", "确定性"),
    "mark_blocked": ("bioinfo_team.nodes.report:mark_blocked", "确定性"),
    "write_report": ("bioinfo_team.nodes.report:write_report", "LLM"),
}

START_NODE = "on_run_start"
END_NODES = ("write_report", "mark_blocked")

# 固定边（源, 目标, 说明）
EDGES: list[tuple[str, str, str]] = [
    ("on_run_start", "requirement_parse", "固定边"),
    ("requirement_parse", "plan_stages", "固定边"),
    ("plan_stages", "dispatch", "固定边"),
    ("dispatch", "executor", "固定边"),
    ("executor", "validate_handoff", "固定边"),
    ("write_report", "__end__", "收工"),
    ("mark_blocked", "__end__", "阻断收工"),
]

# 条件边（源, 目标, 条件说明）
CONDITIONAL_EDGES: list[tuple[str, str, str]] = [
    ("validate_handoff", "executor", "missing 且 round<2（回炉，带 missing）"),
    ("validate_handoff", "mark_blocked", "missing 且 round>=2"),
    ("validate_handoff", "next_stage", "ok"),
    ("next_stage", "dispatch", "cursor<N"),
    ("next_stage", "write_report", "cursor>=N"),
]

# 名字 → (可导入路径, 独立 thread_id 规则)；P2 才用
SUBGRAPHS: dict[str, tuple[str, str]] = {}


def node_kind(name: str) -> str:
    return NODES[name][1]


def mermaid() -> str:
    lines = ["flowchart TD"]
    for name, (_path, kind) in NODES.items():
        shape_open, shape_close = ("(", ")") if kind == "LLM" else ("[", "]")
        lines.append(f'    {name}{shape_open}"{name}<br/>{kind}"{shape_close}')
    for src, dst, label in EDGES:
        # 出口统一写成 __end__：mermaid 里 end 是关键字，写 END 会把图渲染坏
        target = "__end__" if dst == "__end__" else dst
        lines.append(f"    {src} -->|{label}| {target}")
    for src, dst, label in CONDITIONAL_EDGES:
        lines.append(f"    {src} -.->|{label}| {dst}")
    return "\n".join(lines) + "\n"

"""节点注册表：名字 → 可导入路径 + 性质；外加真实主图的边与审核子图声明。

约定：注册表只登记"名字 → 可导入路径 + 性质（LLM/确定性）"，不写 prompt、不拼手册。
`graph --mermaid` 与 `doctor` 都从这里读，保证"看到的图"和"跑的图"是同一份声明。

P2 起主图多两个节点（audit_step / audit_final），它们内部各自跑一张独立的审核子图
（另一个库、另一套 thread），子图结构登记在 `SUBGRAPHS` 与 `audit_mermaid()` 里。
"""

from __future__ import annotations

GRAPH_VERSION = "m2-lite-gates"

# 名字 → (可导入路径, 性质)
NODES: dict[str, tuple[str, str]] = {
    "on_run_start": ("bioinfo_team.nodes.start:on_run_start", "确定性"),
    "requirement_parse": ("bioinfo_team.nodes.requirement:requirement_parse", "LLM"),
    "requirement_gate": ("bioinfo_team.nodes.gate:requirement_gate", "确定性"),
    "doubt_gate": ("bioinfo_team.nodes.gate:doubt_gate", "确定性"),
    "plan_stages": ("bioinfo_team.nodes.planning:plan_stages", "LLM"),
    "dispatch": ("bioinfo_team.nodes.dispatch:dispatch", "确定性"),
    "executor": ("bioinfo_team.nodes.executor:executor", "LLM"),
    "validate_handoff": ("bioinfo_team.nodes.handoff:validate_handoff", "确定性"),
    "audit_step": ("bioinfo_team.graph.audit.nodes:audit_step_node", "LLM"),
    "next_stage": ("bioinfo_team.nodes.dispatch:next_stage", "确定性"),
    "audit_final": ("bioinfo_team.graph.audit.nodes:audit_final_node", "LLM"),
    "mark_blocked": ("bioinfo_team.nodes.report:mark_blocked", "确定性"),
    "write_report": ("bioinfo_team.nodes.report:write_report", "LLM"),
}

START_NODE = "on_run_start"
END_NODES = ("write_report", "mark_blocked")

# 固定边（源, 目标, 说明）
EDGES: list[tuple[str, str, str]] = [
    ("on_run_start", "requirement_parse", "固定边"),
    ("requirement_parse", "requirement_gate", "固定边"),
    ("plan_stages", "dispatch", "固定边"),
    ("dispatch", "executor", "固定边"),
    ("executor", "validate_handoff", "固定边"),
    ("write_report", "__end__", "收工"),
    ("mark_blocked", "__end__", "阻断收工"),
]

# 条件边（源, 目标, 条件说明）
CONDITIONAL_EDGES: list[tuple[str, str, str]] = [
    ("requirement_gate", "doubt_gate", "放行 / 无歧义直通"),
    ("requirement_gate", "requirement_gate", "revise 后仍有剩余歧义再问"),
    ("requirement_gate", "mark_blocked", "reject 拒绝放行 / 超门禁轮数"),
    ("doubt_gate", "plan_stages", "无疑点 / 疑点已放行"),
    ("doubt_gate", "doubt_gate", "还有下一条疑点请求"),
    ("doubt_gate", "mark_blocked", "reject 拒绝放行"),
    ("validate_handoff", "audit_step", "ok（先审再放行）"),
    ("validate_handoff", "executor", "missing 且 round<2（回炉，带 missing）"),
    ("validate_handoff", "mark_blocked", "missing 且 round>=2"),
    ("audit_step", "next_stage", "通过/偏差 → audited"),
    ("audit_step", "executor", "打回且未超限（带 findings）"),
    ("audit_step", "mark_blocked", "升级 / rework_exhausted / audit_failed"),
    ("next_stage", "dispatch", "cursor<N"),
    ("next_stage", "audit_final", "cursor>=N"),
    ("audit_final", "write_report", "通过/偏差"),
    ("audit_final", "executor", "打回且未超限（回 target_stage）"),
    ("audit_final", "mark_blocked", "升级 / final_rework_exhausted / audit_failed"),
]

# 名字 → (说明, 节点清单, thread_id 规则)；审核子图在另一个库、另一套 thread
SUBGRAPHS: dict[str, tuple[str, list[str], str]] = {
    "audit-step": (
        "逐步审核（独立库，只接 {'brief': ...}）",
        ["open_brief", "inspect", "verdict", "write_audit_report"],
        "proj:<项目名>::step:<stage>::r<n>",
    ),
    "audit-final": (
        "终审（独立库，diff 只做清单级）",
        ["open_brief", "inspect", "diff", "verdict", "write_audit_report"],
        "proj:<项目名>::final::r<n>",
    ),
}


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


def audit_mermaid() -> str:
    """两张审核子图的结构（子图节点名与 step.py / final.py 的接线一致）。"""
    lines = ["flowchart TD", '    subgraph audit_step["audit-step（独立库）"]']
    step_nodes = SUBGRAPHS["audit-step"][1]
    lines.extend(f"        s_{name}[{name}]" for name in step_nodes)
    for left, right in zip(step_nodes, step_nodes[1:]):
        lines.append(f"        s_{left} --> s_{right}")
    lines.extend(["    end", '    subgraph audit_final["audit-final（独立库）"]'])
    final_nodes = SUBGRAPHS["audit-final"][1]
    lines.extend(f"        f_{name}[{name}]" for name in final_nodes)
    for left, right in zip(final_nodes, final_nodes[1:]):
        lines.append(f"        f_{left} --> f_{right}")
    lines.append("    end")
    return "\n".join(lines) + "\n"

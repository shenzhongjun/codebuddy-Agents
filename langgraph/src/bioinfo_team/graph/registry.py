"""节点/子图注册表（P0 空表）。

P0 只占位：不注册任何业务节点。P1 起按阶段往这里加，例如

    NODES["on_run_start"] = ("bioinfo_team.nodes.start:on_run_start", "确定性")

约定：注册表只登记"名字 → 可导入路径 + 性质（LLM/确定性）"，
不在这里写 prompt，也不在这里拼手册——prompt 一律来自 prompts.assemble。
"""

from __future__ import annotations

GRAPH_VERSION = "p0-placeholder"

# 名字 → (可导入路径, 性质)
NODES: dict[str, tuple[str, str]] = {}

# 名字 → (可导入路径, 独立 thread_id 规则)
SUBGRAPHS: dict[str, tuple[str, str]] = {}

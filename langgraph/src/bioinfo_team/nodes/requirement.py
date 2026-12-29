"""requirement_parse：把需求解析成条目 + 歧义清单（LLM 节点，mock 下走剧本）。

歧义不做门禁（P1 决定）：`requirement.ambiguities` 非空时
- 选保守默认继续跑；
- 记 `ambiguity:<item>` 到 blockers（前缀区分，不算真阻断）；
- 需求表里单列"待用户确认"，工作报告也会列。
P3 才改成 interrupt 停下来问人。
"""

from __future__ import annotations

from typing import Any

from ..models.base import ModelError, ModelRaised
from ..policy import paths as path_policy
from ..runtime import projection
from ..tools import reports
from . import model_turn, parse_json_block

SOURCES = ("用户决策", "客户需求")


def _normalize(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ModelError("requirement_parse 的响应必须是 JSON 对象")
    raw_items = data.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        raise ModelError("requirement_parse 没给出 requirement.items（不许空）")
    items: list[dict[str, Any]] = []
    for index, item in enumerate(raw_items):
        if not isinstance(item, dict) or not item.get("key") or not item.get("value"):
            raise ModelError(f"requirement.items[{index}] 缺少 key 或 value")
        source = item.get("source", "客户需求")
        if source not in SOURCES:
            raise ModelError(f"requirement.items[{index}].source={source!r} 不合法（可选 {list(SOURCES)}）")
        items.append(
            {
                "key": str(item["key"]),
                "value": str(item["value"]),
                "source": source,
                "explicit": bool(item.get("explicit", False)),
            }
        )
    ambiguities: list[dict[str, Any]] = []
    for index, item in enumerate(data.get("ambiguities", []) or []):
        if not isinstance(item, dict) or not item.get("item"):
            raise ModelError(f"requirement.ambiguities[{index}] 缺少 item")
        ambiguities.append(
            {
                "item": str(item["item"]),
                "why": str(item.get("why", "")),
                "options": [str(option) for option in (item.get("options") or [])],
            }
        )
    return {"items": items, "ambiguities": ambiguities}


def render_requirement_doc(requirement: dict[str, Any]) -> str:
    lines = ["# 需求表", "", "## 已确认口径", "", "| 项 | 取值 | 来源 | 显式 |", "| --- | --- | --- | --- |"]
    for item in requirement["items"]:
        lines.append(
            f"| {item['key']} | {item['value']} | {item['source']} | {'是' if item['explicit'] else '否'} |"
        )
    lines.extend(["", "## 待用户确认", ""])
    if requirement["ambiguities"]:
        for idx, item in enumerate(requirement["ambiguities"], 1):
            options = "；".join(item["options"]) or "（未给选项）"
            lines.append(f"{idx}. {item['item']} —— {item['why']}")
            lines.append(f"   - 保守默认之外的候选：{options}")
    else:
        lines.append("（无）")
    return "\n".join(lines) + "\n"


def requirement_parse(state: dict[str, Any], ctx: Any) -> dict[str, Any]:
    response, call = model_turn(
        ctx,
        node="requirement_parse",
        slot="supervisor",
        view=projection.requirement_view(state),
    )
    if response.raise_kind:
        raise ModelRaised(response.raise_kind, response.raise_detail)

    requirement = _normalize(parse_json_block(response.text, "requirement_parse"))
    rel_path = path_policy.REQUIREMENT_DOC
    artifact, _skipped = reports.write_text(
        ctx.project_root,
        rel_path,
        render_requirement_doc(requirement),
        produced_by="requirement_parse",
        kind="过程物",
        force=ctx.force,
    )
    ambiguities = [f"ambiguity:{item['item']}" for item in requirement["ambiguities"]]
    return {
        "requirement": requirement,
        "artifacts": [artifact],
        "model_calls": [call],
        "blockers": ambiguities,
        "report_paths": {"需求表": rel_path},
    }

"""节点包：只放"一次模型调用"的共用封装，业务逻辑在各自模块里。

为什么单独抽 `model_turn`：四个 LLM 节点都要做同样三件事——把 system prompt 从装配器取来、
把投影视图作为唯一用户消息、把 `prompt_hash/response_sha256` 记进 state（不存正文）。
抽一处就能保证没有节点偷偷手写 system prompt（铁律 1）。
"""

from __future__ import annotations

import json
import re
from typing import Any

from ..models.base import ChatRequest, ChatResponse, ModelError
from ..runtime import projection
from ..runtime.state import ModelCall

JSON_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)

SLOT_ROLE = {
    "supervisor": "supervisor",
    "executor": "executor",
    "audit-step": "audit-step",
    "audit-final": "audit-final",
}


def model_turn(
    ctx: Any,
    *,
    node: str,
    slot: str,
    view: dict[str, Any],
    stage_id: str = "",
    round_no: int = 0,
    turn: int = 1,
    tools: list[dict[str, Any]] | None = None,
    extra_messages: list[dict[str, str]] | None = None,
) -> tuple[ChatResponse, ModelCall]:
    messages: list[dict[str, str]] = [
        {"role": "system", "content": ctx.system_prompt(SLOT_ROLE[slot])},
        {"role": "user", "content": projection.render(view)},
    ]
    if extra_messages:
        messages.extend(extra_messages)
    request = ChatRequest(
        node=node,
        slot=slot,
        stage_id=stage_id,
        round=round_no,
        turn=turn,
        messages=messages,
        tools=tools or [],
    )
    response = ctx.model.chat(request)
    call: ModelCall = {
        "node": node,
        "slot": slot,
        "provider": response.provider,
        "prompt_hash": request.prompt_hash,
        "response_sha256": response.response_sha256,
        "turn": turn,
    }
    return response, call


def parse_json_block(text: str, node: str) -> Any:
    """从模型文本里取 JSON：优先代码围栏，其次整段；解析失败直接报错，不做模糊修补。"""
    raw = (text or "").strip()
    match = JSON_FENCE.search(raw)
    payload = match.group(1).strip() if match else raw
    try:
        return json.loads(payload)
    except json.JSONDecodeError as exc:
        raise ModelError(f"节点 {node} 的响应不是合法 JSON：{exc.msg}（偏移 {exc.pos}）；不许靠猜补全") from exc

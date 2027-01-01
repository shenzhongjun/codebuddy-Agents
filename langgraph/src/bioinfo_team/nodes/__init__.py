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

# 需求/计划/审核要吐整段 JSON，推理模型也要足够额度才够用。
# P1.6 实测不设上限会把请求拖到超时；m0-06 实测 8000 也不够——终审视图（24 条证据 + 差异 + 回执）
# 上一轮推理 token 就吃满 8000，返回 finish_reason=length 且正文 0 字。这里放到 16000。
JSON_MAX_TOKENS = 16000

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
    extra_messages: list[dict[str, Any]] | None = None,
    brief: str | None = None,
    max_tokens: int | None = None,
) -> tuple[ChatResponse, ModelCall]:
    system_content = ctx.system_prompt_brief(brief) if brief else ctx.system_prompt(SLOT_ROLE[slot])
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_content},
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
        max_tokens=max_tokens,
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


def tool_exchange_messages(
    response: ChatResponse,
    results: list[str],
    *,
    id_prefix: str,
) -> list[dict[str, Any]]:
    """把一轮工具调用拼成标准消息：1 条 assistant(tool_calls) + N 条 role=tool。"""
    calls = list(response.tool_calls or [])
    if len(results) != len(calls):
        raise ValueError(f"工具结果数 {len(results)} 与 tool_calls 数 {len(calls)} 不一致")
    payload_calls: list[dict[str, Any]] = []
    tool_messages: list[dict[str, Any]] = []
    for index, (item, content) in enumerate(zip(calls, results), start=1):
        call_id = str(item.get("id") or f"{id_prefix}_{index}")
        payload_calls.append({
            "id": call_id,
            "type": "function",
            "function": {
                "name": str(item.get("name", "")),
                "arguments": json.dumps(item.get("args") or {}, ensure_ascii=False),
            },
        })
        tool_messages.append({
            "role": "tool",
            "tool_call_id": call_id,
            "content": str(content),
        })
    return [
        {"role": "assistant", "content": response.text or "", "tool_calls": payload_calls},
        *tool_messages,
    ]


def tool_result_text(name: str, result: Any, *, max_content: int = 2000) -> str:
    """给模型看的工具结果：fs.read / skill.read 附正文；shell.run 附多行输出；其余用 digest。"""
    body = result.data.get("content") if isinstance(getattr(result, "data", None), dict) else None
    if result.ok and name == "fs.read" and body is not None:
        flag = "已截断" if result.data.get("truncated") else "完整"
        return f"{result.digest()}\n正文（{flag}）：\n{str(body)[:max_content]}"
    if result.ok and name == "skill.read" and body is not None:
        flag = "已截断" if result.data.get("truncated") else "完整"
        return f"{result.digest()}\n正文（{flag}）：\n{str(body)[:max(max_content, 8000)]}"
    data = result.data if isinstance(getattr(result, "data", None), dict) else {}
    if name == "shell.run" and data.get("shell_log"):
        head = list(data["shell_log"].get("stdout_head") or [])[:15]
        err_head = list(data.get("stderr_head") or [])[:5]
        extra = ("\n".join(head)) if head else ""
        if err_head:
            extra += "\n[stderr 前几行] " + " / ".join(err_head)
        return f"{result.digest()}\n{extra}" if extra else result.digest()
    return result.digest()


def parse_json_block(text: str, node: str) -> Any:
    """从模型文本里取 JSON：优先代码围栏，其次整段；解析失败直接报错，不做模糊修补。"""
    raw = (text or "").strip()
    match = JSON_FENCE.search(raw)
    payload = match.group(1).strip() if match else raw
    try:
        return json.loads(payload)
    except json.JSONDecodeError as exc:
        raise ModelError(f"节点 {node} 的响应不是合法 JSON：{exc.msg}（偏移 {exc.pos}）；不许靠猜补全") from exc


RETRY_HINT = (
    "上一次输出不是合法 JSON。请**只输出 JSON**，不要解释、不要 Markdown 代码围栏，"
    "严格按 output_schema 的键名与层级。"
)


def model_json_turn(
    ctx: Any,
    *,
    node: str,
    slot: str,
    view: dict[str, Any],
    retries: int = 1,
    brief: str | None = None,
    stage_id: str = "",
    round_no: int = 0,
    turn: int = 1,
) -> tuple[Any, list[ModelCall]]:
    """要一份 JSON：解析失败最多重试 `retries` 次（每次都是一次真实调用，计入预算）。

    预算用完时适配器会抛 ModelError，这里不吞、不无限重试。

    `stage_id` / `round_no` / `turn` 会带进 ChatRequest（P2 审核子图按轮次挑剧本要用），
    主管侧两个节点保持默认值即可。
    """
    calls: list[ModelCall] = []
    response, call = model_turn(
        ctx,
        node=node,
        slot=slot,
        view=view,
        brief=brief,
        max_tokens=JSON_MAX_TOKENS,
        stage_id=stage_id,
        round_no=round_no,
        turn=turn,
    )
    calls.append(call)
    if response.raise_kind:
        raise ModelError(f"{response.raise_kind}: {response.raise_detail}")

    attempts = 1
    while True:
        try:
            return parse_json_block(response.text, node), calls
        except ModelError:
            if attempts > retries:
                # 诊断信息：空正文时最需要知道是不是推理 token 吃光了答复额度（P1.6 教训）
                usage = response.usage or {}
                reasoning = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
                raise ModelError(
                    f"节点 {node} 的响应不是合法 JSON：正文 {len(response.text or '')} 字，"
                    f"finish_reason={response.finish_reason or '（空）'}，"
                    f"总 token={usage.get('total_tokens')}，推理 token={reasoning}；不许靠猜补全"
                ) from None
            attempts += 1
            response, call = model_turn(
                ctx,
                node=f"{node}:retry",
                slot=slot,
                view=view,
                brief=brief,
                max_tokens=JSON_MAX_TOKENS,
                stage_id=stage_id,
                round_no=round_no,
                turn=turn,
                extra_messages=[
                    {"role": "assistant", "content": (response.text or "")[:2000]},
                    {"role": "user", "content": RETRY_HINT},
                ],
            )
            calls.append(call)
            if response.raise_kind:
                raise ModelError(f"{response.raise_kind}: {response.raise_detail}")

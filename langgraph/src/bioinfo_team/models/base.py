"""模型适配层接口：节点只依赖 `ChatModel.chat(request) -> ChatResponse`。

三条铁律在这里落地：
- 不写死模型名：槽位从 `models.registry` 解析，本模块只认"请求/响应"两件事；
- provider 缺失即失败（`ModelConfigError`，退出码 2），绝不静默回落 mock；
- 响应只回 `text` + `tool_calls`，正文不进 state（节点只存 `response_sha256`）。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Protocol


class ModelError(RuntimeError):
    """模型侧失败（剧本缺格、响应不合规等）。"""

    exit_code = 1


class ModelConfigError(ModelError):
    """配置缺失/非法：按 usage 处理，退出码 2。"""

    exit_code = 2


class TransientModelError(ModelError):
    """可重试的传输层失败：只用于原生超时与连接错误（4xx/5xx/JSON 不合规都不算）。"""


class MockScriptGap(ModelConfigError):
    """mock 剧本缺格：必须说清缺哪一格。"""

    exit_code = 2


class ModelRaised(ModelError):
    """剧本 `raise` 动作触发的失败（ToolError / ModelError / MissingArtifact）。"""

    def __init__(self, kind: str, detail: str) -> None:
        super().__init__(f"{kind}: {detail}")
        self.kind = kind
        self.detail = detail


@dataclass
class ChatRequest:
    node: str
    slot: str
    stage_id: str
    round: int
    turn: int
    messages: list[dict[str, str]]
    tools: list[dict[str, Any]] = field(default_factory=list)
    max_tokens: int | None = None

    @property
    def prompt_hash(self) -> str:
        payload = json.dumps(
            {"messages": self.messages, "tools": [tool.get("name") for tool in self.tools]},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass
class ChatResponse:
    text: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    provider: str = ""
    model: str = ""
    raise_kind: str = ""
    raise_detail: str = ""
    finish_reason: str = ""
    usage: dict[str, Any] = field(default_factory=dict)

    @property
    def response_sha256(self) -> str:
        payload = json.dumps(
            {"text": self.text, "tool_calls": self.tool_calls, "raise": [self.raise_kind, self.raise_detail]},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class ChatModel(Protocol):
    provider: str
    model: str

    def chat(self, request: ChatRequest) -> ChatResponse: ...

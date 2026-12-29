"""mock 模型：响应只来自剧本文件，绝不联网、绝不读时钟、绝不随机。

确定性定义：同一 `(node, stage, round, turn, prompt_hash)` 必须得到字节级相同的响应。
实现方式：剧本按这四个键做纯查表，命中多条时取"过滤条件最多"的那条，仍然多条则报歧义。

剧本格式（`tests/fixtures/mock/*.toml`，也接受 `BIOINFO_TEAM_MOCK_SCRIPT`）：

    version = 1
    name = "e2e"

    [[responses]]
    node = "requirement_parse"      # 必填
    stage = "stage1"                # 可选过滤
    round = 1                       # 可选过滤
    turn = 1                        # 可选过滤
    text = "……"
    tool_calls = [{ name = "shell.run", args = { cmd = "pwd" } }]   # 可选
    raise = { kind = "ToolError", detail = "注入失败" }              # 可选，三动作之一

缺格即报错并指明缺哪一格（退出码 2），不做任何兜底。
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .base import ChatModel, ChatRequest, ChatResponse, MockScriptGap, ModelConfigError

RAISE_KINDS = ("ToolError", "ModelError", "MissingArtifact")


@dataclass
class Entry:
    node: str
    text: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    raise_kind: str = ""
    raise_detail: str = ""
    stage: str | None = None
    round: int | None = None
    turn: int | None = None
    prompt_hash: str | None = None

    def specificity(self) -> int:
        return sum(
            1
            for value in (self.stage, self.round, self.turn, self.prompt_hash)
            if value is not None
        )

    def matches(self, request: ChatRequest) -> bool:
        if self.stage is not None and self.stage != request.stage_id:
            return False
        if self.round is not None and int(self.round) != int(request.round):
            return False
        if self.turn is not None and int(self.turn) != int(request.turn):
            return False
        if self.prompt_hash is not None and self.prompt_hash != request.prompt_hash:
            return False
        return True

    def signature(self) -> tuple:
        return (
            self.text,
            tuple(sorted((call.get("name", ""), repr(sorted(call.get("args", {}).items()))) for call in self.tool_calls)),
            self.raise_kind,
            self.raise_detail,
        )


@dataclass
class MockScript:
    name: str
    path: Path
    entries: list[Entry]

    def select(self, request: ChatRequest) -> Entry:
        candidates = [entry for entry in self.entries if entry.node == request.node and entry.matches(request)]
        if not candidates:
            raise MockScriptGap(
                f"剧本 {self.path} 缺格：node={request.node} stage={request.stage_id or '-'} "
                f"round={request.round} turn={request.turn}；请在剧本里补一条对应 [[responses]]"
            )
        best_score = max(entry.specificity() for entry in candidates)
        best = [entry for entry in candidates if entry.specificity() == best_score]
        if len(best) > 1:
            signatures = {entry.signature() for entry in best}
            if len(signatures) > 1:
                raise ModelConfigError(
                    f"剧本 {self.path} 歧义：node={request.node} stage={request.stage_id or '-'} "
                    f"round={request.round} turn={request.turn} 命中 {len(best)} 条且内容不同，"
                    f"请把过滤条件写细（补 stage/round/turn/prompt_hash）"
                )
        return best[0]


def load_script(path: str | Path) -> MockScript:
    target = Path(path).expanduser()
    try:
        raw = target.read_bytes()
    except OSError as exc:
        raise ModelConfigError(f"读不到 mock 剧本：{target}：{exc}") from exc
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ModelConfigError(f"mock 剧本无法解析：{target}：{exc}") from exc

    responses = data.get("responses")
    if not isinstance(responses, list) or not responses:
        raise ModelConfigError(f"mock 剧本缺少 [[responses]]：{target}")
    entries: list[Entry] = []
    for index, item in enumerate(responses):
        node = item.get("node")
        if not node:
            raise ModelConfigError(f"剧本第 {index + 1} 条 [[responses]] 缺 node：{target}")
        raised = item.get("raise") or {}
        kind = str(raised.get("kind", "") or "")
        if kind and kind not in RAISE_KINDS:
            raise ModelConfigError(f"剧本 {node} 的 raise.kind={kind!r} 不合法（可选 {list(RAISE_KINDS)}）")
        entries.append(
            Entry(
                node=str(node),
                text=str(item.get("text", "") or ""),
                tool_calls=list(item.get("tool_calls", []) or []),
                raise_kind=kind,
                raise_detail=str(raised.get("detail", "") or ""),
                stage=item.get("stage"),
                round=item.get("round"),
                turn=item.get("turn"),
                prompt_hash=item.get("prompt_hash"),
            )
        )
    return MockScript(name=str(data.get("name", target.stem)), path=target, entries=entries)


class MockModel(ChatModel):
    provider = "mock"

    def __init__(self, script: MockScript, fake_now: str) -> None:
        if not fake_now:
            raise ModelConfigError(
                "mock 模式必须给假时钟：设 BIOINFO_TEAM_FAKE_NOW=YYYY-MM-DDTHH:MM:SS（禁止读真实时钟）"
            )
        self.script = script
        self.model = f"mock:{script.name}"
        self.fake_now = fake_now
        self.call_count = 0
        self._seen: dict[tuple, ChatResponse] = {}

    def chat(self, request: ChatRequest) -> ChatResponse:
        key = (request.node, request.stage_id, request.round, request.turn, request.prompt_hash)
        if key in self._seen:
            return self._seen[key]
        entry = self.script.select(request)
        response = ChatResponse(
            text=entry.text,
            tool_calls=entry.tool_calls,
            provider=self.provider,
            model=self.model,
            raise_kind=entry.raise_kind,
            raise_detail=entry.raise_detail,
        )
        self.call_count += 1
        self._seen[key] = response
        return response

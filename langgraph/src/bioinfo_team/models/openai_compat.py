"""真模型适配器（openai 兼容端点，标准库 urllib，不新增依赖）。

约定：
- `base_url` 按**完整** `/chat/completions` 端点用，不在代码里再拼路径（换供应商只改配置）；
- 只读配置、只发一次请求，不落 prompt/响应正文到磁盘、不打印；密钥只进请求头；
- 失败一律抛 `ModelError`（退出码 1），配置缺失抛 `ModelConfigError`（退出码 2），不静默回落 mock。

`chat()` 的返回值只带 `text` / `tool_calls` / `usage`；`response_sha256` 只吃前两者，
所以 usage 波动不影响确定性验收。
"""

from __future__ import annotations

import http.client
import json
import os
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from .base import (
    ChatModel,
    ChatRequest,
    ChatResponse,
    ModelConfigError,
    ModelError,
    TransientModelError,
)
from . import token_ledger

REQUIRED_FIELDS = ("provider", "model", "base_url", "api_key")
DEFAULT_TIMEOUT_S = 300
DEFAULT_TEMPERATURE = 0.2
ERROR_BODY_CHARS = 300
ENV_BUDGET = "BIOINFO_TEAM_LLM_BUDGET"
DEFAULT_BUDGET = 6
DEFAULT_MAX_TOKENS = 4000
RETRY_BACKOFF_S = 5


@dataclass
class SlotConfig:
    slot: str
    provider: str = ""
    model: str = ""
    base_url: str = ""
    api_key: str = ""  # 只在内存里用；不许进 state / 日志 / 报告

    def missing(self) -> list[str]:
        return [name for name in REQUIRED_FIELDS if not getattr(self, name)]

    def describe(self) -> str:
        """脱敏描述，可安全打印。"""
        key = "***" if self.api_key else "（空）"
        return f"slot={self.slot} provider={self.provider} model={self.model} base_url={self.base_url} key={key}"


def validate(slot_config: SlotConfig, *, hint: str = "") -> None:
    missing = slot_config.missing()
    if not missing:
        return
    message = (
        f"模型槽位 {slot_config.slot} 缺必填项 {missing}。三处可填：\n"
        f"  1) config/models.toml 的 [slots.{slot_config.slot}]（provider/model/base_url）\n"
        f"  2) 环境变量 BIOINFO_TEAM_PROVIDER / BIOINFO_TEAM_BASE_URL / BIOINFO_TEAM_API_KEY\n"
        f"  3) ~/.config/bioinfo-team/secrets.toml（600）里的 api_key"
    )
    if hint:
        message += f"\n  提示：{hint}"
    raise ModelConfigError(message)


def _tool_schema(tools: list[dict]) -> list[dict]:
    """把工具档案转成 OpenAI tools 格式（参数一律字符串，够用且不容易编造）。"""
    payload = []
    for tool in tools or []:
        params = tool.get("params") or {}
        payload.append({
            "type": "function",
            "function": {
                "name": tool.get("name", ""),
                "description": tool.get("description", ""),
                "parameters": {
                    "type": "object",
                    "properties": {
                        key: {"type": "string", "description": str(desc)}
                        for key, desc in params.items()
                    },
                    "additionalProperties": False,
                },
            },
        })
    return payload


class OpenAICompatModel(ChatModel):
    provider = "openai_compat"

    def __init__(self, slot_config: SlotConfig) -> None:
        validate(slot_config)
        self.config = slot_config
        self.model = slot_config.model
        self.timeout = float(os.environ.get("BIOINFO_TEAM_HTTP_TIMEOUT", DEFAULT_TIMEOUT_S))
        # 默认非流式保持原行为；长思考模型可设 BIOINFO_TEAM_HTTP_STREAM=1 避免非流式收包超时。
        self.stream = os.environ.get("BIOINFO_TEAM_HTTP_STREAM", "0") == "1"
        try:
            self.budget = int(os.environ.get(ENV_BUDGET, DEFAULT_BUDGET))
        except ValueError:
            self.budget = DEFAULT_BUDGET
        self.calls: list[dict] = []  # 每次调用一条：node / token / 耗时（不含 prompt 与正文）
        self._run_tokens = 0  # 本进程累计 token（只在配置了总账时用于单进程上限判断）

    @property
    def remaining(self) -> int:
        return max(0, self.budget - len(self.calls))

    def _record(self, request: ChatRequest, status: str, latency: float, usage: dict, detail: str = "") -> None:
        self.calls.append({
            "node": request.node,
            "slot": request.slot,
            "model": self.config.model,
            "status": status,
            "latency_s": round(latency, 2),
            "total_tokens": (usage or {}).get("total_tokens"),
            "usage": usage or {},
            "detail": detail[:200],
        })

    # ------------------------------------------------------------------ 请求

    def _spend(self, tokens: int) -> None:
        """记账：本进程累计 + 全局总账（总账未配置时只累加进程内数字）。"""
        charged = max(0, int(tokens))
        self._run_tokens += charged
        token_ledger.charge(charged)

    def _payload(self, request: ChatRequest) -> dict:
        payload: dict = {
            "model": self.config.model,
            "messages": request.messages,
            "temperature": DEFAULT_TEMPERATURE,
            "stream": bool(getattr(self, "stream", False)),
        }
        if request.tools:
            payload["tools"] = _tool_schema(request.tools)
            payload["tool_choice"] = "auto"
        payload["max_tokens"] = self._max_tokens(request)
        return payload

    def _max_tokens(self, request: ChatRequest) -> int:
        """答复上限：请求自带 > 环境变量 BIOINFO_TEAM_MAX_TOKENS > 默认 1200。

        P1.6 实测：不设上限时，端点能把请求拖到 10 分钟以上直接超时；加上限后 11 秒返回。
        """
        if request.max_tokens:
            return int(request.max_tokens)
        override = os.environ.get("BIOINFO_TEAM_MAX_TOKENS")
        if override:
            return int(override)
        return DEFAULT_MAX_TOKENS

    def chat(self, request: ChatRequest) -> ChatResponse:
        """发一次请求；仅对**原生超时/连接错误**重试一次（同一请求最多 2 次尝试）。

        4xx/5xx、JSON 不合规、token 预算类错误一律不重试——那些重试只会重复烧钱或重复撞同一堵墙。
        """
        last: TransientModelError | None = None
        for attempt in (1, 2):
            if attempt > 1:
                time.sleep(RETRY_BACKOFF_S)
            self._ensure_allowed(request)
            try:
                return self._post(request)
            except TransientModelError as exc:
                last = exc
                if attempt == 2:
                    raise
                continue
        raise last  # pragma: no cover - 循环只有两种出口

    def _ensure_allowed(self, request: ChatRequest) -> None:
        """每次尝试（含重试）前的两道闸：调用次数预算 + token 总账预留。"""
        if self.remaining <= 0:
            raise ModelError(
                f"LLM 调用预算用完（上限 {self.budget} 次，已发 {len(self.calls)} 次）。"
                f"按约定停下报告，不自动加额度、不自动重试。"
            )
        body = json.dumps(self._payload(request), ensure_ascii=False).encode("utf-8")
        prompt_est = max(1, len(body) // 2)
        token_ledger.check(prompt_est + int(self._max_tokens(request)), self._run_tokens)

    def _post(self, request: ChatRequest) -> ChatResponse:
        started = time.monotonic()
        body = json.dumps(self._payload(request), ensure_ascii=False).encode("utf-8")
        # 发请求前做预算预检：中文 UTF-8 约 3 字节/token，除以 2 属于偏高估（宁保守不少算）。
        # 不够就抛错停下，绝不发 HTTP 请求，也不进网络重试。
        prompt_est = max(1, len(body) // 2)
        reserve = prompt_est + int(self._max_tokens(request))
        token_ledger.check(reserve, self._run_tokens)
        http_request = urllib.request.Request(
            self.config.base_url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.config.api_key}",
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(http_request, timeout=self.timeout) as response:
                if getattr(self, "stream", False):
                    data = self._read_stream(response)
                    raw = None
                else:
                    raw = response.read()
                    data = None
        except urllib.error.HTTPError as exc:
            detail = exc.read()[:ERROR_BODY_CHARS].decode("utf-8", errors="replace")
            self._record(request, "http_error", time.monotonic() - started, {}, f"HTTP {exc.code}")
            # 5xx：服务端可能已推理并计费，保守记 prompt_est；4xx 明确拒绝通常未推理，记 0
            self._spend(prompt_est if exc.code >= 500 else 0)
            raise ModelError(f"模型端点返回 HTTP {exc.code}：{detail}".strip()) from exc
        except urllib.error.URLError as exc:
            self._record(request, "network_error", time.monotonic() - started, {}, str(exc.reason))
            self._spend(prompt_est)
            raise TransientModelError(f"连不上模型端点 {self.config.base_url}：{exc.reason}") from exc
        except (TimeoutError, socket.timeout, http.client.HTTPException) as exc:
            self._record(request, "timeout", time.monotonic() - started, {}, type(exc).__name__)
            self._spend(prompt_est)
            raise TransientModelError(f"模型端点超时或流中断（{self.timeout}s）：{self.config.base_url}") from exc

        try:
            if data is None:
                data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            self._record(request, "bad_json", time.monotonic() - started, {}, str(exc))
            self._spend(prompt_est)
            raise ModelError(f"模型端点返回的不是合法 JSON：{exc}") from exc

        choices = data.get("choices") or []
        if not choices:
            self._record(request, "no_choices", time.monotonic() - started, dict(data.get("usage") or {}), "无 choices")
            self._spend(int((data.get("usage") or {}).get("total_tokens") or 0) or prompt_est)
            raise ModelError(f"模型端点没给 choices：{json.dumps(data, ensure_ascii=False)[:ERROR_BODY_CHARS]}")
        message = choices[0].get("message") or {}
        usage = dict(data.get("usage") or {})
        self._record(request, "ok", time.monotonic() - started, usage)
        actual = int(usage.get("total_tokens") or 0)
        self._spend(actual if actual > 0 else reserve)
        return ChatResponse(
            text=str(message.get("content") or ""),
            tool_calls=[self._tool_call(item) for item in (message.get("tool_calls") or [])],
            provider=self.provider,
            model=str(data.get("model") or self.config.model),
            finish_reason=str(choices[0].get("finish_reason") or ""),
            usage=usage,
        )

    @staticmethod
    def _read_stream(response: Any) -> dict[str, Any]:
        """读取 OpenAI 兼容 SSE 分片并拼回标准非流式响应 dict（reasoning_content 不混入正文）。"""
        content_parts: list[str] = []
        tool_parts: dict[int, dict[str, Any]] = {}
        role = "assistant"
        finish_reason = ""
        usage: dict[str, Any] = {}
        model = ""
        for raw_line in response:
            line = raw_line.decode("utf-8", "replace").strip() if isinstance(raw_line, (bytes, bytearray)) else str(raw_line).strip()
            if not line or line.startswith(":"):
                continue
            if not line.startswith("data:"):
                continue
            data_str = line[5:].strip()
            if not data_str or data_str == "[DONE]":
                if data_str == "[DONE]":
                    break
                continue
            chunk = json.loads(data_str)
            if not isinstance(chunk, dict):
                continue
            if chunk.get("error"):
                raise ValueError(f"流式端点返回 error：{str(chunk.get('error'))[:300]}")
            model = model or str(chunk.get("model") or "")
            if isinstance(chunk.get("usage"), dict) and chunk["usage"]:
                usage = dict(chunk["usage"])
            for ch in (chunk.get("choices") or []):
                if ch.get("finish_reason"):
                    finish_reason = str(ch["finish_reason"])
                delta = ch.get("delta") or {}
                if delta.get("role"):
                    role = str(delta["role"])
                piece = delta.get("content")
                if isinstance(piece, str) and piece:
                    content_parts.append(piece)
                for tc in (delta.get("tool_calls") or []):
                    idx = int(tc.get("index", 0) or 0)
                    slot = tool_parts.setdefault(idx, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                    if tc.get("id"):
                        slot["id"] = str(tc["id"])
                    if tc.get("type"):
                        slot["type"] = str(tc["type"])
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        slot["function"]["name"] += str(fn["name"])
                    if fn.get("arguments"):
                        slot["function"]["arguments"] += str(fn["arguments"])
        message: dict[str, Any] = {"role": role, "content": "".join(content_parts)}
        if tool_parts:
            message["tool_calls"] = [tool_parts[k] for k in sorted(tool_parts)]
        return {
            "model": model,
            "usage": usage,
            "choices": [{"message": message, "finish_reason": finish_reason or "stop"}],
        }

    @staticmethod
    def _tool_call(item: dict) -> dict:
        function = item.get("function") or {}
        raw_args = function.get("arguments")
        try:
            args = json.loads(raw_args) if isinstance(raw_args, str) and raw_args.strip() else (raw_args or {})
        except json.JSONDecodeError:
            args = {"_raw": str(raw_args)[:200]}
        if not isinstance(args, dict):
            args = {"_raw": str(args)[:200]}
        parsed = {"name": str(function.get("name", "")), "args": args}
        call_id = str(item.get("id") or "")
        if call_id:
            parsed["id"] = call_id
        return parsed

"""BIOINFO_TEAM_HTTP_STREAM=1 流式拼接与超时恢复测试。"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bioinfo_team.models import token_ledger
from bioinfo_team.models.base import ChatRequest, ModelError, TransientModelError
from bioinfo_team.models.openai_compat import OpenAICompatModel, SlotConfig

ENDPOINT = "https://example.invalid/v1/chat/completions"


def _slot() -> SlotConfig:
    return SlotConfig(slot="supervisor", provider="scnet", model="fake-model", base_url=ENDPOINT, api_key="sk-test")


def _request(tools=None) -> ChatRequest:
    return ChatRequest(
        node="requirement_parse",
        slot="supervisor",
        stage_id="",
        round=0,
        turn=1,
        messages=[{"role": "user", "content": "需求测试"}],
        max_tokens=16000,
        tools=tools or [],
    )


def _sse_lines(chunks: list[dict]) -> list[bytes]:
    out = [b": keep-alive\n\n"]
    for c in chunks:
        out.append(f"data: {json.dumps(c, ensure_ascii=False)}\n\n".encode("utf-8"))
    out.append(b"data: [DONE]\n\n")
    return out


class _FakeResponse:
    def __init__(self, lines: list[bytes]) -> None:
        self._lines = list(lines)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __iter__(self):
        return iter(self._lines)

    def read(self) -> bytes:
        return b"".join(self._lines)


class _TimeoutAfterOneChunk:
    def __init__(self, first: bytes) -> None:
        self._first = first

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __iter__(self):
        yield self._first
        raise TimeoutError("simulated idle timeout")


class OpenAIStreamCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.ledger = Path(self._tmp.name) / "token-ledger.json"
        self._env = mock.patch.dict(os.environ, {
            token_ledger.LEDGER_ENV: str(self.ledger),
            token_ledger.BUDGET_ENV: "500000",
            "BIOINFO_TEAM_HTTP_STREAM": "1",
        })
        self._env.start()

    def tearDown(self) -> None:
        self._env.stop()
        self._tmp.cleanup()

    def test_stream_payload_and_text_and_finish_reason(self) -> None:
        usage = {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30}
        lines = _sse_lines([
            {"model": "fake-model", "choices": [{"delta": {"role": "assistant", "reasoning_content": "思考..."}}]},
            {"model": "fake-model", "choices": [{"delta": {"reasoning_content": "继续想", "content": "{\"a\":"}}]},
            {"model": "fake-model", "choices": [{"delta": {"content": " 1}"}, "finish_reason": "length"}]},
            {"choices": [], "usage": usage},
        ])
        captured = {}

        def fake_urlopen(req, timeout=None):
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return _FakeResponse(lines)

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            resp = OpenAICompatModel(_slot()).chat(_request())
        self.assertTrue(captured["body"]["stream"])
        self.assertEqual(resp.text, '{"a": 1}')
        self.assertEqual(resp.finish_reason, "length")
        self.assertEqual(token_ledger.spent(), 30)

    def test_stream_assembles_tool_calls_and_charges_real_usage(self) -> None:
        usage = {"prompt_tokens": 50, "completion_tokens": 120, "total_tokens": 170}
        lines = _sse_lines([
            {"choices": [{"delta": {"role": "assistant", "tool_calls": [
                {"index": 0, "id": "call_1", "type": "function", "function": {"name": "shell.run", "arguments": "{\"command\":"}}
            ]}}]},
            {"choices": [{"delta": {"tool_calls": [
                {"index": 0, "function": {"arguments": "\"ls -la\"}"}}
            ]}}]},
            {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
            {"choices": [], "usage": usage},
        ])
        req = _request(tools=[{"name": "shell.run", "description": "run", "parameters": {"type": "object"}}])
        with mock.patch("urllib.request.urlopen", lambda r, timeout=None: _FakeResponse(lines)):
            model = OpenAICompatModel(_slot())
            resp = model.chat(req)
        self.assertEqual(len(resp.tool_calls), 1)
        self.assertEqual(resp.tool_calls[0]["name"], "shell.run")
        self.assertEqual(resp.tool_calls[0]["args"], {"command": "ls -la"})
        self.assertEqual(resp.usage["total_tokens"], 170)
        self.assertEqual(token_ledger.spent(), 170)
        self.assertEqual(model.calls[-1]["status"], "ok")

    def test_stream_idle_timeout_retries_and_recovers(self) -> None:
        good = _sse_lines([
            {"choices": [{"delta": {"role": "assistant", "content": "{\"ok\": true}"}, "finish_reason": "stop"}]},
            {"choices": [], "usage": {"total_tokens": 88}},
        ])
        first = b'data: {"choices":[{"delta":{"role":"assistant","reasoning_content":"x"}}]}\n\n'
        responses = [_TimeoutAfterOneChunk(first), _FakeResponse(good)]
        with mock.patch("urllib.request.urlopen", lambda r, timeout=None: responses.pop(0)), \
             mock.patch("bioinfo_team.models.openai_compat.time.sleep", lambda s: None):
            model = OpenAICompatModel(_slot())
            resp = model.chat(_request())
        self.assertEqual(resp.text, '{"ok": true}')
        m0 = OpenAICompatModel(_slot())
        prompt_est = max(1, len(json.dumps(m0._payload(_request()), ensure_ascii=False).encode("utf-8")) // 2)
        self.assertEqual(token_ledger.spent(), prompt_est + 88, "超时那次按规则记 prompt_est，成功那次记实际 usage")
        statuses = [c["status"] for c in model.calls]
        self.assertEqual(statuses, ["timeout", "ok"])

    def test_default_non_stream_unchanged(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("BIOINFO_TEAM_HTTP_STREAM", None)
            m = OpenAICompatModel(_slot())
            self.assertFalse(m._payload(_request())["stream"])


if __name__ == "__main__":
    unittest.main()

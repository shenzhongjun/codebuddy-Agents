"""P1.5 真模型适配器（openai 兼容）的离线用例：不联网，只验证请求形状与解析。

用假的 urlopen 顶替真实请求，断言：
- base_url 按完整端点用，不在代码里拼 `/chat/completions`；
- 请求头带 Bearer，body 里含 model/messages/tools；
- 响应被解析成 text + tool_calls + usage；
- 失败时抛 ModelError，且错误信息里不出现 key。
"""

from __future__ import annotations

import io
import json
import unittest
from unittest import mock

from bioinfo_team.models.base import ChatRequest, ModelConfigError, ModelError
from bioinfo_team.models.openai_compat import OpenAICompatModel, SlotConfig, validate

KEY = "sk-TEST-KEY-NEVER-PRINT"
ENDPOINT = "https://api.example.com/api/llm/v1/chat/completions"


def _slot(**overrides) -> SlotConfig:
    base = dict(slot="supervisor", provider="scnet", model="fake-model", base_url=ENDPOINT, api_key=KEY)
    base.update(overrides)
    return SlotConfig(**base)


class _Response:
    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args) -> None:
        return None


class ValidateCase(unittest.TestCase):
    def test_missing_fields_listed(self) -> None:
        for missing in ("provider", "model", "base_url", "api_key"):
            with self.subTest(missing=missing):
                slot = _slot(**{missing: ""})
                with self.assertRaises(ModelConfigError) as ctx:
                    validate(slot)
                self.assertIn(missing, str(ctx.exception))

    def test_describe_masks_key(self) -> None:
        self.assertNotIn(KEY, _slot().describe())


class ChatCase(unittest.TestCase):
    def _request(self) -> ChatRequest:
        return ChatRequest(
            node="requirement_parse",
            slot="supervisor",
            stage_id="",
            round=0,
            turn=1,
            messages=[{"role": "user", "content": "假需求"}],
            tools=[{"name": "fs.read", "description": "读文件", "params": {"path": "相对路径"}}],
        )

    def test_uses_exact_endpoint_and_parses(self) -> None:
        model = OpenAICompatModel(_slot())
        captured: dict = {}

        def fake_urlopen(request, timeout=None):
            captured["url"] = request.full_url
            captured["headers"] = dict(request.header_items())
            captured["body"] = json.loads(request.data.decode("utf-8"))
            captured["timeout"] = timeout
            return _Response({
                "model": "fake-model",
                "choices": [{
                    "message": {
                        "content": "收到",
                        "tool_calls": [{
                            "type": "function",
                            "function": {"name": "fs.read", "arguments": json.dumps({"path": "inputs/a.tsv"})},
                        }],
                    },
                }],
                "usage": {"prompt_tokens": 11, "completion_tokens": 2, "total_tokens": 13},
            })

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            response = model.chat(self._request())

        self.assertEqual(captured["url"], ENDPOINT, "base_url 必须按完整端点用，不许再拼路径")
        self.assertEqual(captured["body"]["model"], "fake-model")
        self.assertEqual(captured["body"]["tools"][0]["function"]["name"], "fs.read")
        self.assertTrue(captured["headers"]["Authorization"].endswith(KEY))
        self.assertEqual(response.text, "收到")
        self.assertEqual(response.tool_calls, [{"name": "fs.read", "args": {"path": "inputs/a.tsv"}}])
        self.assertEqual(response.usage["total_tokens"], 13)
        self.assertNotIn(KEY, json.dumps({"text": response.text, "tool": response.tool_calls}))

    def test_http_error_becomes_model_error_without_key(self) -> None:
        import urllib.error

        model = OpenAICompatModel(_slot())

        def fake_urlopen(request, timeout=None):
            raise urllib.error.HTTPError(ENDPOINT, 401, "Unauthorized", {}, io.BytesIO(b'{"error":"bad key"}'))

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            with self.assertRaises(ModelError) as ctx:
                model.chat(self._request())
        self.assertIn("401", str(ctx.exception))
        self.assertNotIn(KEY, str(ctx.exception))

    def test_connection_error_becomes_model_error(self) -> None:
        import urllib.error

        model = OpenAICompatModel(_slot())

        def fake_urlopen(request, timeout=None):
            raise urllib.error.URLError("no route to host")

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            with self.assertRaises(ModelError):
                model.chat(self._request())


if __name__ == "__main__":
    unittest.main()

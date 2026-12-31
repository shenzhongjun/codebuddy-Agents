"""M0-11 前的离线单测：超时重试（只重试传输层）+ report_view 阶段状态修复。

对应用户批准的边界：
- 只重试原生超时/连接错误，最多 1 次（同请求最多 2 次尝试），间隔 5 秒；
- 4xx/5xx、JSON 不合规、token 预算类错误一律不重试；
- 每次尝试都重新过调用预算与 token 账本预检，失败尝试照常记账。
"""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from bioinfo_team.models import token_ledger
from bioinfo_team.models.base import ChatRequest, ModelError, TransientModelError
from bioinfo_team.models.openai_compat import RETRY_BACKOFF_S, OpenAICompatModel, SlotConfig
from bioinfo_team.runtime import projection

KEY = "sk-RESILIENCE-TEST-KEY"
ENDPOINT = "https://api.example.com/api/llm/v1/chat/completions"


def _slot() -> SlotConfig:
    return SlotConfig(slot="supervisor", provider="scnet", model="fake-model", base_url=ENDPOINT, api_key=KEY)


def _request(max_tokens: int = 100) -> ChatRequest:
    return ChatRequest(
        node="audit_final_verdict", slot="supervisor", stage_id="stage2", round=0, turn=1,
        messages=[{"role": "user", "content": "给个结论"}], max_tokens=max_tokens,
    )


class _Resp:
    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args) -> None:
        return None


def _ok(total_tokens: int = 1800) -> _Resp:
    return _Resp({
        "model": "fake-model",
        "choices": [{"message": {"content": '{"verdict": "通过"}', "tool_calls": []}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": total_tokens - 1, "completion_tokens": 1, "total_tokens": total_tokens},
    })


def _prompt_est(model: OpenAICompatModel, request: ChatRequest) -> int:
    body = json.dumps(model._payload(request), ensure_ascii=False).encode("utf-8")
    return max(1, len(body) // 2)


class RetryCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.ledger = Path(self._tmp.name) / "token-ledger.json"
        self._env = mock.patch.dict(os.environ, {
            token_ledger.LEDGER_ENV: str(self.ledger),
            token_ledger.BUDGET_ENV: "200000",
        })
        self._env.start()
        # 重试间隔真等 5 秒太慢，这里替换成空转，但仍断言"只等一次、间隔 5 秒"
        self._sleep = mock.patch("bioinfo_team.models.openai_compat.time.sleep")
        self._sleep_mock = self._sleep.start()

    def tearDown(self) -> None:
        self._sleep.stop()
        self._env.stop()
        self._tmp.cleanup()

    def test_timeout_then_success_retries_once_and_charges_both(self) -> None:
        model = OpenAICompatModel(_slot())
        request = _request()
        est = _prompt_est(model, request)
        calls: list[int] = []

        def fake_urlopen(req, timeout=None):
            calls.append(1)
            if len(calls) == 1:
                raise TimeoutError("read timed out")
            return _ok(1800)

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            response = model.chat(request)

        self.assertEqual(len(calls), 2, "超时一次后应恰好再试一次")
        self.assertEqual(response.text, '{"verdict": "通过"}')
        self._sleep_mock.assert_called_once_with(RETRY_BACKOFF_S)
        # 失败那次按 prompt 估算记账，成功那次按真实 usage 记账，合计不多不少
        self.assertEqual(token_ledger.spent(), est + 1800)

    def test_http_4xx_not_retried(self) -> None:
        model = OpenAICompatModel(_slot())
        calls: list[int] = []

        def fake_urlopen(req, timeout=None):
            calls.append(1)
            raise urllib.error.HTTPError(ENDPOINT, 401, "Unauthorized", {}, io.BytesIO(b"bad key"))

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            with self.assertRaises(ModelError) as ctx:
                model.chat(_request())

        self.assertEqual(len(calls), 1, "4xx 属于明确拒绝，不许重试")
        self.assertNotIsInstance(ctx.exception, TransientModelError)
        self._sleep_mock.assert_not_called()

    def test_two_timeouts_raise_after_exactly_two_attempts(self) -> None:
        model = OpenAICompatModel(_slot())
        request = _request()
        est = _prompt_est(model, request)
        calls: list[int] = []

        def fake_urlopen(req, timeout=None):
            calls.append(1)
            raise TimeoutError("read timed out")

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            with self.assertRaises(TransientModelError):
                model.chat(request)

        self.assertEqual(len(calls), 2, "同一请求总共最多 2 次尝试")
        self.assertEqual(token_ledger.spent(), est * 2, "两次失败都要记账")

    def test_budget_exhausted_is_not_retried(self) -> None:
        with mock.patch.dict(os.environ, {token_ledger.BUDGET_ENV: "1000"}):
            model = OpenAICompatModel(_slot())
            calls: list[int] = []

            def fake_urlopen(req, timeout=None):
                calls.append(1)
                return _ok(990)

            with mock.patch("urllib.request.urlopen", fake_urlopen):
                model.chat(_request())  # 先把额度用到接近上限
                with self.assertRaises(ModelError) as ctx:
                    model.chat(_request())

            self.assertIn("TOKEN_BUDGET_EXCEEDED", str(ctx.exception))
            self.assertEqual(len(calls), 1, "预算不够时一次 HTTP 都不许发，更不许重试")


class ReportViewCase(unittest.TestCase):
    def test_each_stage_uses_its_own_audit_record(self) -> None:
        """原 bug：只存最后一阶段的 stage_runtime 被拿去填所有阶段。"""
        state = {
            "project": {"name": "mvp", "type": "gwas"},
            "plan": {"stages": [
                {"stage_id": "stage1", "name": "样本行数核对"},
                {"stage_id": "stage2", "name": "lambda 区间核对"},
            ]},
            "handoff_checks": [
                {"stage_id": "stage1", "ok": True, "round": 1},
                {"stage_id": "stage2", "ok": True, "round": 1},
            ],
            "stage_runtime": {"stage_id": "stage2", "status": "audited", "round": 1},
            "audit_runs": [
                {"family": "step", "stage_id": "stage1", "round": 1, "verdict": "通过", "report_path": "reports/审核1-stage1-r1.md"},
                {"family": "step", "stage_id": "stage2", "round": 1, "verdict": "通过", "report_path": "reports/审核1-stage2-r1.md"},
                {"family": "final", "stage_id": "", "round": 1, "verdict": "通过", "report_path": "reports/审核2-r1.md"},
            ],
            "final_audit": {"verdict": "通过"},
            "artifacts": [{"path": "reports/stage1.md"}],
        }
        view = projection.report_view(state, [])
        rows = {row["stage_id"]: row for row in view["plan_summary"]}
        self.assertEqual(rows["stage1"]["status"], "audited")
        self.assertEqual(rows["stage1"]["last_verdict"], "通过")
        self.assertEqual(rows["stage2"]["status"], "audited")
        self.assertEqual(view["final_verdict"], "通过")
        self.assertEqual(view["final_audit_report"], "reports/审核2-r1.md")
        rules = "".join(view["summary_rules"])
        self.assertIn("300", rules)
        self.assertIn("<tool_call>", rules)

    def test_pending_stage_not_marked_audited(self) -> None:
        state = {
            "plan": {"stages": [{"stage_id": "stage1"}, {"stage_id": "stage2"}]},
            "handoff_checks": [{"stage_id": "stage1", "ok": True, "round": 1}],
            "stage_runtime": {"stage_id": "stage2", "status": "running", "round": 1},
            "audit_runs": [],
        }
        rows = {row["stage_id"]: row for row in projection.report_view(state, [])["plan_summary"]}
        self.assertEqual(rows["stage1"]["status"], "done")
        self.assertEqual(rows["stage2"]["status"], "running")
        self.assertEqual(rows["stage1"]["last_verdict"], "")


if __name__ == "__main__":
    unittest.main()

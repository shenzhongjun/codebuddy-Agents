"""M0 真跑改造的离线用例（0 次模型调用、0 次联网）。

覆盖方案第 5 节五处改动的可离线验证部分：
- M0-2：需求视图带 `inputs/` 小文件正文，且只放相对路径、超大文件被截断；
- M0-3：阶段上限受 `BIOINFO_TEAM_MAX_STAGES` 约束，固定执行体产物被规范化；
- M0-5：持久化 token 总账（跨实例累计、超额前置拒绝、超时保守记账、不落 prompt/key）。
"""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from bioinfo_team.models import token_ledger
from bioinfo_team.models.base import ChatRequest, ModelError
from bioinfo_team.models.openai_compat import OpenAICompatModel, SlotConfig
from bioinfo_team.nodes import planning
from bioinfo_team.runtime import projection

KEY = "sk-M0-TEST-KEY-NEVER-PRINT"
ENDPOINT = "https://api.example.com/api/llm/v1/chat/completions"


def _slot() -> SlotConfig:
    return SlotConfig(slot="supervisor", provider="scnet", model="fake-model", base_url=ENDPOINT, api_key=KEY)


def _request(max_tokens: int = 100, content: str = "假需求") -> ChatRequest:
    return ChatRequest(
        node="requirement_parse",
        slot="supervisor",
        stage_id="",
        round=0,
        turn=1,
        messages=[{"role": "user", "content": content}],
        max_tokens=max_tokens,
    )


class _Response:
    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args) -> None:
        return None


def _ok_response(total_tokens: int) -> _Response:
    return _Response({
        "model": "fake-model",
        "choices": [{"message": {"content": "收到"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": total_tokens - 1, "completion_tokens": 1, "total_tokens": total_tokens},
    })


class _TempProject:
    """带 inputs/ 的临时项目根。"""

    def __enter__(self) -> Path:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        (root / "inputs").mkdir()
        return root

    def __exit__(self, *args) -> None:
        self._tmp.cleanup()


# --------------------------------------------------------------------- M0-2


class RequirementExcerptCase(unittest.TestCase):
    def test_excerpt_carries_text_and_relative_path(self) -> None:
        with _TempProject() as root:
            (root / "inputs" / "requirement.md").write_text(
                "# 需求\n样本数已确认为 200，无疑义。\n", encoding="utf-8"
            )
            view = projection.requirement_view({"project": {"root": str(root)}})
            excerpts = view["input_excerpts"]
            self.assertEqual(len(excerpts), 1)
            self.assertIn("样本数已确认为 200", excerpts[0]["excerpt"])
            self.assertEqual(excerpts[0]["path"], "inputs/requirement.md")
            self.assertNotIn(str(root), json.dumps(view, ensure_ascii=False))
            self.assertIn("inputs/requirement.md", view["inputs"])

    def test_large_file_truncated_within_limits(self) -> None:
        with _TempProject() as root:
            (root / "inputs" / "big.txt").write_text("x" * 50000, encoding="utf-8")
            excerpts = projection.requirement_view({"project": {"root": str(root)}})["input_excerpts"]
            self.assertEqual(len(excerpts), 1)
            self.assertLessEqual(len(excerpts[0]["excerpt"]), 4000)

    def test_total_chars_capped(self) -> None:
        with _TempProject() as root:
            for index in range(5):
                (root / "inputs" / f"f{index}.txt").write_text("y" * 4000, encoding="utf-8")
            excerpts = projection.requirement_view({"project": {"root": str(root)}})["input_excerpts"]
            self.assertLessEqual(sum(len(item["excerpt"]) for item in excerpts), 12000)

    def test_non_text_suffix_skipped(self) -> None:
        with _TempProject() as root:
            (root / "inputs" / "raw.bin").write_bytes(b"\x00\x01\x02")
            excerpts = projection.requirement_view({"project": {"root": str(root)}})["input_excerpts"]
            self.assertEqual(excerpts, [])


# --------------------------------------------------------------------- M0-3


class StageLimitCase(unittest.TestCase):
    def test_max_stages_from_env_and_schema_not_mutated(self) -> None:
        with mock.patch.dict(os.environ, {"BIOINFO_TEAM_MAX_STAGES": "2"}):
            view = projection.plan_view({"project": {}, "requirement": {}})
            self.assertEqual(view["max_stages"], 2)
            self.assertEqual(view["output_schema"]["stages"]["max_items"], 2)
        self.assertEqual(projection.OUTPUT_SCHEMA_PLAN["stages"]["max_items"], 8, "全局 schema 不许被原地改")

    def test_max_stages_default_and_clamped(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("BIOINFO_TEAM_MAX_STAGES", None)
            self.assertEqual(projection.plan_view({"project": {}})["max_stages"], 8)
        with mock.patch.dict(os.environ, {"BIOINFO_TEAM_MAX_STAGES": "99"}):
            self.assertEqual(projection.plan_view({"project": {}})["max_stages"], 8)

    def test_fixed_executor_normalizes_expected_artifacts(self) -> None:
        with _TempProject() as root:
            (root / "inputs" / "a.txt").write_text("x\n", encoding="utf-8")
            scripted = {"stages": [{
                "stage_id": "stage1",
                "name": "核对",
                "baseline_refs": ["inputs/a.txt"],
                "script_paths": ["scripts/不存在.sh"],
                "expected_artifacts": ["deliverable/随便.md"],
                "checklist": ["核对行数"],
            }]}
            ctx = SimpleNamespace(
                json_retries=0,
                project_root=str(root),
                candidate_refs=["inputs/a.txt"],
                executor_fixed=True,
                run_no=1,
                force=True,
            )
            with mock.patch.object(planning, "model_json_turn", lambda *a, **k: (scripted, [])):
                state = planning.plan_stages({}, ctx)
            stages = state["plan"]["stages"]
            self.assertEqual(stages[0]["expected_artifacts"], ["reports/stage1.md"])
            self.assertEqual(stages[0]["script_paths"], [])
            self.assertFalse(state.get("blockers"), state.get("blockers"))

    def test_non_fixed_executor_keeps_model_artifacts(self) -> None:
        with _TempProject() as root:
            (root / "inputs" / "a.txt").write_text("x\n", encoding="utf-8")
            scripted = {"stages": [{
                "stage_id": "stage1",
                "name": "核对",
                "baseline_refs": ["inputs/a.txt"],
                "script_paths": [],
                "expected_artifacts": ["deliverable/x.md"],
                "checklist": ["核对行数"],
            }]}
            ctx = SimpleNamespace(
                json_retries=0,
                project_root=str(root),
                candidate_refs=["inputs/a.txt"],
                executor_fixed=False,
                run_no=1,
                force=True,
            )
            with mock.patch.object(planning, "model_json_turn", lambda *a, **k: (scripted, [])):
                state = planning.plan_stages({}, ctx)
            self.assertEqual(state["plan"]["stages"][0]["expected_artifacts"], ["deliverable/x.md"])

    def test_stage_count_over_limit_blocked(self) -> None:
        with _TempProject() as root:
            (root / "inputs" / "a.txt").write_text("x\n", encoding="utf-8")
            stage = {
                "stage_id": "stage1",
                "name": "核对",
                "baseline_refs": ["inputs/a.txt"],
                "script_paths": [],
                "expected_artifacts": ["reports/stage1.md"],
                "checklist": ["核对行数"],
            }
            scripted = {"stages": [dict(stage, stage_id=f"stage{i}") for i in range(1, 4)]}
            ctx = SimpleNamespace(
                json_retries=0,
                project_root=str(root),
                candidate_refs=["inputs/a.txt"],
                executor_fixed=False,
                run_no=1,
                force=True,
            )
            with mock.patch.dict(os.environ, {"BIOINFO_TEAM_MAX_STAGES": "2"}):
                with mock.patch.object(planning, "model_json_turn", lambda *a, **k: (scripted, [])):
                    state = planning.plan_stages({}, ctx)
            self.assertTrue(any("超出" in item for item in state["blockers"]), state["blockers"])


# --------------------------------------------------------------------- 审核取证视图


class AuditInspectViewCase(unittest.TestCase):
    """m0-01 真跑暴露的问题：审核员只凭 fs.stat 下结论、还编造未执行的动作。

    这里把手算过的两条硬约束钉住，避免以后改视图时被悄悄删掉。
    """

    def test_rules_demand_real_reading_and_forbid_unverified_claims(self) -> None:
        view = projection.audit_inspect_view(
            {"baseline_paths": ["inputs/sample.fam"], "target_dir": "reports/",
             "step_checklist": ["行数为 200"], "project_type": "gwas"},
            evidence=[], blocked_reads=[], turns_left=3,
        )
        rules = "".join(view["rules"])
        self.assertIn("fs.read", rules)
        self.assertIn("不算取证", rules)
        self.assertIn("框架确定性对账", rules)
        self.assertIn("没有真正执行过", rules)
        # m0-03：模型只看摘要索引就说"没取到正文"，这里钉住"正文在对话里"这句指路
        self.assertIn("摘要索引", rules)
        self.assertIn("工具 fs.read 结果", rules)


# --------------------------------------------------------------------- 审核证据索引


class AuditEvidenceLineCase(unittest.TestCase):
    """m0-05 的教训：证据索引里必须有可数的机械事实，否则审核模型只能判“证据不足”。"""

    def _result(self, **over):
        from bioinfo_team.tools.registry import ToolResult
        base = dict(
            ok=True,
            text="inputs/sample.fam size=982 sha256=abc…（截断=False）",
            data={
                "path": "inputs/sample.fam",
                "content": "FAM1 IND1 0 0 1 1\nFAM2 IND2 0 0 1 1\n",
                "sha256": "abc",
                "size": 42,
                "truncated": False,
            },
        )
        base.update(over)
        return ToolResult(**base)

    def test_fs_read_evidence_carries_line_count_and_first_line(self) -> None:
        from bioinfo_team.graph.audit import nodes as audit_nodes
        line = audit_nodes.evidence_line("fs.read", "inputs/sample.fam", self._result())
        self.assertIn("共 2 行", line)
        self.assertIn("FAM1 IND1", line)

    def test_truncated_read_is_labelled_as_partial(self) -> None:
        from bioinfo_team.graph.audit import nodes as audit_nodes
        result = self._result(data={
            "path": "inputs/sample.fam", "content": "FAM1 IND1\n", "sha256": "abc",
            "size": 99999, "truncated": True,
        })
        line = audit_nodes.evidence_line("fs.read", "inputs/sample.fam", result)
        self.assertIn("截断", line)
        self.assertNotIn("共 1 行", line, "截断时必须说明是部分，不能报成总数")


# --------------------------------------------------------------------- M0-5


class TokenLedgerCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.ledger = Path(self._tmp.name) / "token-ledger.json"
        self._env = mock.patch.dict(os.environ, {
            token_ledger.LEDGER_ENV: str(self.ledger),
            token_ledger.BUDGET_ENV: "20000",
        })
        self._env.start()

    def tearDown(self) -> None:
        self._env.stop()
        self._tmp.cleanup()

    def test_disabled_when_env_absent(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(token_ledger.LEDGER_ENV, None)
            self.assertFalse(token_ledger.enabled())
            self.assertEqual(token_ledger.spent(), 0)
            self.assertEqual(token_ledger.charge(500), 0)

    def test_charge_accumulates_across_instances(self) -> None:
        model = OpenAICompatModel(_slot())
        with mock.patch("urllib.request.urlopen", lambda req, timeout=None: _ok_response(1800)):
            model.chat(_request())
        self.assertEqual(token_ledger.spent(), 1800)

        # 新实例（等价于一次新的 run / resume）读到的是同一份账本
        second = OpenAICompatModel(_slot())
        with mock.patch("urllib.request.urlopen", lambda req, timeout=None: _ok_response(1200)):
            second.chat(_request())
        self.assertEqual(token_ledger.spent(), 3000)

    def test_rejects_before_http_when_budget_exhausted(self) -> None:
        calls: list[int] = []

        def fake_urlopen(request, timeout=None):
            calls.append(1)
            return _ok_response(1800)

        model = OpenAICompatModel(_slot())
        with mock.patch("urllib.request.urlopen", fake_urlopen):
            model.chat(_request(max_tokens=100))
            with self.assertRaises(ModelError) as ctx:
                model.chat(_request(max_tokens=20000))
        self.assertIn("TOKEN_BUDGET_EXCEEDED", str(ctx.exception))
        self.assertEqual(len(calls), 1, "超额必须在发 HTTP 之前就拒绝")

    def test_run_cap_rejects_within_process(self) -> None:
        with mock.patch.dict(os.environ, {token_ledger.RUN_CAP_ENV: "2500"}):
            model = OpenAICompatModel(_slot())
            with mock.patch("urllib.request.urlopen", lambda req, timeout=None: _ok_response(1800)):
                model.chat(_request(max_tokens=100))
                with self.assertRaises(ModelError) as ctx:
                    model.chat(_request(max_tokens=1000))
            self.assertIn("RUN_TOKEN_CAP_EXCEEDED", str(ctx.exception))

    def test_timeout_charges_prompt_estimate(self) -> None:
        model = OpenAICompatModel(_slot())
        request = _request()

        def boom(req, timeout=None):
            raise TimeoutError("timeout")

        body = json.dumps(model._payload(request), ensure_ascii=False).encode("utf-8")
        expected = max(1, len(body) // 2)
        with mock.patch("urllib.request.urlopen", boom):
            with mock.patch("bioinfo_team.models.openai_compat.time.sleep"):
                with self.assertRaises(ModelError):
                    model.chat(request)
        # 超时是传输层错误，按批准策略最多重试 1 次 → 两次失败各记一次 prompt 估算
        self.assertEqual(token_ledger.spent(), expected * 2)
        self.assertEqual(model._run_tokens, expected * 2)

    def test_corrupt_ledger_refuses_instead_of_resetting(self) -> None:
        self.ledger.write_text("{ 这不是 JSON", encoding="utf-8")
        with self.assertRaises(ModelError) as ctx:
            token_ledger.spent()
        self.assertIn("损坏", str(ctx.exception))
        model = OpenAICompatModel(_slot())
        with mock.patch("urllib.request.urlopen", lambda req, timeout=None: _ok_response(10)):
            with self.assertRaises(ModelError):
                model.chat(_request())

    def test_ledger_holds_no_prompt_or_key(self) -> None:
        model = OpenAICompatModel(_slot())
        secret_prompt = "机密需求正文-不许落盘-ZZZ"
        with mock.patch("urllib.request.urlopen", lambda req, timeout=None: _ok_response(1900)):
            model.chat(_request(content=secret_prompt))
        raw = self.ledger.read_text(encoding="utf-8")
        self.assertNotIn(secret_prompt, raw)
        self.assertNotIn("机密", raw)
        self.assertNotIn(KEY, raw)
        self.assertEqual(json.loads(raw)["spent_tokens"], 1900)

    def test_atomic_write_keeps_single_file(self) -> None:
        token_ledger.charge(10)
        token_ledger.charge(20)
        self.assertEqual(token_ledger.spent(), 30)
        leftovers = [p.name for p in self.ledger.parent.iterdir() if p.name.endswith(".tmp")]
        self.assertEqual(leftovers, [], "临时文件必须被 os.replace 换掉，不留残渣")


if __name__ == "__main__":
    unittest.main()

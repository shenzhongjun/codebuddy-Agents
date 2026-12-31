"""M1 契约：标准 OpenAI 工具消息链、执行体正文回灌、审核受限只读 shell。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from bioinfo_team.audit import independence
from bioinfo_team.graph.audit import nodes as audit_nodes
from bioinfo_team.models.base import ChatResponse
from bioinfo_team.models.openai_compat import OpenAICompatModel
from bioinfo_team.nodes import tool_exchange_messages, tool_result_text
from bioinfo_team.nodes import executor as executor_mod
from bioinfo_team.tools import registry


class ToolMessageContractCase(unittest.TestCase):
    def test_tool_call_preserves_id_when_endpoint_returns_it(self) -> None:
        item = {
            "id": "call_abc",
            "type": "function",
            "function": {"name": "fs.read", "arguments": json.dumps({"path": "inputs/a.txt"})},
        }
        parsed = OpenAICompatModel._tool_call(item)
        self.assertEqual(parsed["id"], "call_abc")
        self.assertEqual(parsed["name"], "fs.read")
        self.assertEqual(parsed["args"], {"path": "inputs/a.txt"})

    def test_exchange_messages_use_assistant_tool_calls_and_tool_role(self) -> None:
        response = ChatResponse(
            text="",
            tool_calls=[
                {"id": "call_1", "name": "shell.run", "args": {"cmd": "wc -l inputs/a.txt"}},
                {"name": "fs.read", "args": {"path": "inputs/b.txt"}},
            ],
        )
        messages = tool_exchange_messages(response, ["out1", "out2"], id_prefix="probe_turn1")
        self.assertEqual(len(messages), 3)
        assistant = messages[0]
        self.assertEqual(assistant["role"], "assistant")
        self.assertEqual(assistant["tool_calls"][0]["id"], "call_1")
        args_text = assistant["tool_calls"][0]["function"]["arguments"]
        self.assertEqual(json.loads(args_text), {"cmd": "wc -l inputs/a.txt"})
        self.assertEqual(messages[1], {"role": "tool", "tool_call_id": "call_1", "content": "out1"})
        second_id = assistant["tool_calls"][1]["id"]
        self.assertTrue(second_id)
        self.assertEqual(messages[2]["tool_call_id"], second_id)
        self.assertEqual(messages[2]["role"], "tool")

    def test_executor_receives_fs_body_in_tool_message(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "inputs").mkdir()
            (root / "inputs" / "a.txt").write_text("VALUE=42\nLINE2\n", encoding="utf-8")
            ctx = SimpleNamespace(
                project_root=str(root), provider="mock", graph_version="test",
                executor_fixed=False, run_no=1,
            )
            seen_extra: list[list[dict]] = []
            responses = [
                ChatResponse(
                    text="",
                    tool_calls=[{"id": "read_1", "name": "fs.read", "args": {"path": "inputs/a.txt"}}],
                ),
                ChatResponse(text="已读完"),
            ]

            def fake_turn(_ctx, **kwargs):
                seen_extra.append(list(kwargs.get("extra_messages") or []))
                return responses.pop(0), {"node": "executor"}

            state = {"stage_runtime": {"stage_id": "stage1", "round": 1, "status": "running"}}
            with mock.patch.object(executor_mod, "model_turn", side_effect=fake_turn):
                executor_mod.executor(state, ctx)

            self.assertEqual(len(seen_extra), 2)
            second = seen_extra[1]
            tool_msgs = [m for m in second if m.get("role") == "tool"]
            self.assertEqual(len(tool_msgs), 1, second)
            self.assertIn("VALUE=42", str(tool_msgs[0]["content"]))

    def test_executor_recovers_from_shell_token_deny_and_writes_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "inputs").mkdir()
            (root / "inputs" / "lambda.txt").write_text("lambda\t1.02\n", encoding="utf-8")
            ctx = SimpleNamespace(
                project_root=str(root), provider="mock", graph_version="test",
                executor_fixed=False, run_no=1, force=True,
            )
            responses = [
                ChatResponse(
                    text="",
                    tool_calls=[{
                        "id": "c1", "name": "shell.run",
                        "args": {"cmd": "cat inputs/lambda.txt | wc -l"},
                    }],
                ),
                ChatResponse(
                    text="",
                    tool_calls=[{
                        "id": "c2", "name": "reports.write",
                        "args": {"content": "# lambda 核对报告\nlambda=1.02，在 0.9～1.1 之间。\n"},
                    }],
                ),
                ChatResponse(text="已完成核对并写出报告"),
            ]

            def fake_turn(_ctx, **kwargs):
                return responses.pop(0), {"node": "executor"}

            state = {
                "stage_runtime": {"stage_id": "stage1", "round": 1, "status": "running"},
                "plan": {"stages": [{"stage_id": "stage1", "baseline_refs": ["inputs/lambda.txt"],
                                    "checklist": ["核对 lambda"], "expected_artifacts": ["reports/stage1.md"]}],
                         "cursor": 0},
            }
            with mock.patch.object(executor_mod, "model_turn", side_effect=fake_turn):
                out = executor_mod.executor(state, ctx)

            self.assertEqual(len(responses), 0, "遇到 shell 词法拒绝后应继续后续模型轮次，而不是第一轮就 break")
            self.assertTrue((root / "reports" / "stage1.md").is_file(), out)
            self.assertEqual(out["stage_runtime"]["blockers"], [])
            self.assertEqual(out["stage_runtime"]["status"], "running")
            self.assertTrue(out["shell_log"], "被拒绝的 shell 记录也应留痕")
        self.assertFalse(executor_mod._should_stop("deny_token:>", tool_name="shell.run"))
        self.assertTrue(executor_mod._should_stop("write_jail", tool_name="shell.run"))
        self.assertTrue(executor_mod._should_stop("path_outside_project:x", tool_name="shell.run"))


class AuditShellCase(unittest.TestCase):
    def test_shell_precheck_rules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "inputs").mkdir()
            (root / "reports").mkdir()
            (root / "inputs" / "sample.fam").write_text("x\n", encoding="utf-8")
            (root / "reports" / "stage1.md").write_text("secret\n", encoding="utf-8")

            self.assertTrue(independence.check_audit_shell("wc -l inputs/sample.fam", root=root).allowed)
            for cmd in (
                "cat reports/x.md",
                "wc -l reports/stage1.md",
                "head supervisor/plan.md",
                "grep secret workspace/log.txt",
                "python3 -c 'print(1)'",
            ):
                with self.subTest(cmd=cmd):
                    self.assertFalse(independence.check_audit_shell(cmd, root=root).allowed, cmd)

    def test_auditor_profiles_have_shell_run_but_no_write_tool(self) -> None:
        for profile in ("auditor_base", "auditor_final"):
            ids = {spec.id for spec in registry.tools_for(profile)}
            self.assertIn("shell.run", ids)
            self.assertNotIn("reports.write", ids)

    def test_final_diff_excludes_process_reports_and_keeps_real_deliverables(self) -> None:
        from bioinfo_team.runtime import projection
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "reports").mkdir()
            (root / "deliverable").mkdir()
            (root / "reports" / "stage1.md").write_text("阶段报告\n", encoding="utf-8")
            ctx = SimpleNamespace(project_root=str(root))
            cfg = SimpleNamespace(
                ctx=ctx, expected_artifacts=["reports/stage1.md"],
                reference_dir="", deliverable_dir="deliverable",
                audit_report_paths=["reports/审核1-stage1-r1.md"],
                claim_paths=["reports/stage1.md"], requirement_items=[],
            )
            out = audit_nodes.compute_diff({"evidence": []}, cfg)
            diff = out["deliverable_diff"]
            self.assertEqual(diff["expected"], [], diff)
            self.assertEqual(diff["actual"], [], diff)
            self.assertEqual(diff["missing"], [], diff)
            self.assertTrue(any("期望 0 项、实际 0 项、缺 0 项" in s for s in out["evidence"]), out["evidence"])

            cfg.expected_artifacts = ["reports/stage1.md", "deliverable/real.tsv"]
            out2 = audit_nodes.compute_diff({"evidence": []}, cfg)
            self.assertEqual(out2["deliverable_diff"]["missing"], ["deliverable/real.tsv"], out2)

        view = projection.report_view({})
        self.assertTrue(any("管线脚本" in rule for rule in view["summary_rules"]), view["summary_rules"])

    def test_verdict_never_merges_model_invented_evidence(self) -> None:
        cfg = audit_nodes.AuditContext(
            family="step",
            ctx=SimpleNamespace(json_retries=0),
            stage_id="stage1", round_no=1,
        )
        state = {
            "brief": {"baseline_paths": ["inputs/a"], "step_checklist": ["核对"]},
            "evidence": ["fs.read 真实结果"],
        }
        payload = {
            "verdict": "通过", "findings": [],
            "evidence": ["编造的 cat -A 输出：lambda=1.02"],
        }
        with mock.patch.object(audit_nodes, "model_json_turn", return_value=(payload, [{"prompt_hash": "p", "response_sha256": "r"}])):
            out = audit_nodes.audit_verdict(state, cfg)
        self.assertEqual(out["evidence"], ["fs.read 真实结果"], out["evidence"])

    def test_executor_last_turn_report_counts_as_done(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "inputs").mkdir()
            (root / "inputs" / "lambda.txt").write_text("1.02\n", encoding="utf-8")
            ctx = SimpleNamespace(
                project_root=str(root), provider="mock", graph_version="test",
                executor_fixed=False, run_no=1, force=True,
            )
            responses = [
                *[
                    ChatResponse(tool_calls=[{
                        "id": f"r{i}", "name": "fs.read", "args": {"path": "inputs/lambda.txt"},
                    }])
                    for i in range(1, 4)
                ],
                ChatResponse(tool_calls=[{
                    "id": "w4", "name": "reports.write",
                    "args": {"content": "# stage2 报告\nlambda=1.02，通过。\n"},
                }]),
            ]
            views: list[dict] = []

            def fake_turn(_ctx, **kwargs):
                views.append(kwargs["view"])
                return responses.pop(0), {"node": "executor"}

            state = {
                "stage_runtime": {"stage_id": "stage2", "round": 1, "status": "running"},
                "plan": {"stages": [{"stage_id": "stage2", "baseline_refs": ["inputs/lambda.txt"],
                                    "checklist": ["核对"], "expected_artifacts": ["reports/stage2.md"]}],
                         "cursor": 0},
            }
            with mock.patch.object(executor_mod, "EXECUTOR_MAX_TURNS", 4):
                with mock.patch.object(executor_mod, "model_turn", side_effect=fake_turn):
                    out = executor_mod.executor(state, ctx)

            self.assertEqual(len(views), 4)
            self.assertEqual(views[-1].get("loop_turn"), 4)
            self.assertTrue(views[-1].get("final_turn_instruction"))
            self.assertEqual(out["stage_runtime"]["blockers"], [], out["stage_runtime"])
            self.assertTrue((root / "reports" / "stage2.md").is_file())

    def test_inspect_reminds_once_when_model_only_writes_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "inputs").mkdir()
            (root / "inputs" / "lambda.txt").write_text("lambda\t1.02\n", encoding="utf-8")
            ctx = SimpleNamespace(project_root=str(root), provider="mock")
            cfg = audit_nodes.AuditContext(family="step", ctx=ctx, stage_id="stage1", round_no=1)
            responses = [
                ChatResponse(text="我已经查过了，是 1.02", tool_calls=[]),
                ChatResponse(tool_calls=[{"id": "r1", "name": "fs.read", "args": {"path": "inputs/lambda.txt"}}]),
                ChatResponse(text="完成"),
            ]
            captured: list[list[dict]] = []

            def fake_turn(*_args, **kwargs):
                captured.append(list(kwargs.get("extra_messages") or []))
                return responses.pop(0), {"node": "audit"}

            with mock.patch.object(audit_nodes, "model_turn", side_effect=fake_turn):
                out = audit_nodes.inspect({}, cfg)

            self.assertEqual(len(responses), 0, "纯文字未调工具时不应第一轮就结束")
            self.assertTrue(any("fs.read" in s and "<TAB>" in s for s in out["evidence"]), out["evidence"])
            second_texts = [str(m.get("content")) for m in captured[1] if m.get("role") == "user"]
            self.assertTrue(any("提醒" in s for s in second_texts), captured[1])

    def test_inspect_executes_allowed_shell_and_denies_report_shell(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "inputs").mkdir()
            (root / "reports").mkdir()
            (root / "inputs" / "sample.fam").write_text("".join(f"r{i}\n" for i in range(50)), encoding="utf-8")
            (root / "reports" / "stage1.md").write_text("执行体自述\n", encoding="utf-8")
            ctx = SimpleNamespace(project_root=str(root), provider="mock")
            cfg = audit_nodes.AuditContext(family="step", ctx=ctx, stage_id="stage1", round_no=1)
            responses = [
                ChatResponse(
                    text="",
                    tool_calls=[
                        {"id": "s1", "name": "shell.run", "args": {"cmd": "wc -l inputs/sample.fam"}},
                        {"id": "s2", "name": "shell.run", "args": {"cmd": "cat reports/stage1.md"}},
                    ],
                ),
                ChatResponse(text="取证完成"),
            ]
            captured: list[list[dict]] = []

            def fake_turn(*_args, **kwargs):
                captured.append(list(kwargs.get("extra_messages") or []))
                return responses.pop(0), {"node": "audit_step_inspect"}

            with mock.patch.object(audit_nodes, "model_turn", side_effect=fake_turn):
                out = audit_nodes.inspect({}, cfg)

            self.assertTrue(any("wc -l" in line for line in out["evidence"]), out["evidence"])
            self.assertTrue(any("blocked_read" in item for item in out["blocked_reads"]), out["blocked_reads"])
            tool_msgs = [m for m in captured[-1] if m.get("role") == "tool"]
            by_id = {m["tool_call_id"]: m for m in tool_msgs}
            self.assertEqual({m["tool_call_id"] for m in tool_msgs}, {"s1", "s2"}, tool_msgs)
            # 按请求顺序核对：s1 拿到正常命令摘要，s2 拿到拒绝信息
            assistant_ids = [
                c["id"] for m in captured[-1] if m.get("role") == "assistant"
                for c in m.get("tool_calls", [])
            ]
            self.assertEqual(len(assistant_ids), 2)
            self.assertIn("denied", str(by_id[assistant_ids[1]]["content"]))


if __name__ == "__main__":
    unittest.main()

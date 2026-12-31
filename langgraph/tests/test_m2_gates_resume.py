"""M2-lite 离线测试：人工门禁 interrupt 续跑 + 传输异常断点恢复 + 业务阻断区分。

全部走 MockModel / 本地包装模型抛 TransientModelError，不触网、不发真模型请求。
"""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest import mock

import _p1_harness as H

from bioinfo_team.graph import main as graph_main  # noqa: E402
from bioinfo_team.graph.audit import nodes as audit_nodes  # noqa: E402
from bioinfo_team.models.base import TransientModelError  # noqa: E402
from bioinfo_team.runtime import checkpointer, runner  # noqa: E402


class _FlakyModel:
    """包在 MockModel 外面：对命中规则的首次调用抛 TransientModelError，并记录全部调用。"""

    def __init__(self, inner, fail_rule, shared_log: list[str], fired: dict[str, bool]):
        self._inner = inner
        self._fail_rule = fail_rule
        self._log = shared_log
        self._fired = fired

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def chat(self, request):
        node = getattr(request, "node", "")
        key = f"{node}:{getattr(request, 'stage_id', '')}:{getattr(request, 'turn', 0)}"
        self._log.append(key)
        if not self._fired.get(key) and self._fail_rule(request):
            self._fired[key] = True
            raise TransientModelError(f"模拟传输超时且重试耗尽（{node}）")
        return self._inner.chat(request)


def _patch_flaky(fail_rule, shared_log: list[str], fired: dict[str, bool]):
    orig_build = runner.RunContext.build.__func__

    def build_and_wrap(cls, *args, **kwargs):
        ctx = orig_build(cls, *args, **kwargs)
        ctx.model = _FlakyModel(ctx.model, fail_rule, shared_log, fired)
        return ctx

    return mock.patch.object(runner.RunContext, "build", new=classmethod(build_and_wrap))


def _build_ctx(state_dir: Path, proj: Path, project_type: str, script: str, mode: str) -> runner.RunContext:
    return runner.RunContext.build(
        project_root=proj,
        project_name="demo",
        project_type=project_type,
        provider="mock",
        script_path=str(H.MOCK_DIR / script),
        state_dir=state_dir,
        repo_root=H.REPO_ROOT,
        manifest_path=None,
        mode=mode,
        force=False,
        crash_after=None,
    )


class RequirementGateCliTest(unittest.TestCase):
    def test_pause_bare_resume_rejected_then_approve_exit0(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)

        with H.env(**H.standard_env(tmp_path, script="ambiguous.toml")):
            code, out, err = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "methylation", "--json",
            ])
            self.assertEqual(code, 3, f"预期门禁暂停退出码 3：{err}\n{out}")
            payload = H.json_out(out)
            self.assertTrue(payload["awaiting_gate"])
            self.assertEqual(payload["pending_gate"]["kind"], "需求口径")
            self.assertIn("人群来源", payload["pending_gate"]["question"])

            # 门禁暂停前零副作用：无门禁文件、无计划书、无收工报告
            self.assertFalse((proj / "supervisor" / "门禁-需求口径.md").exists())
            self.assertFalse((proj / "supervisor" / "计划书.md").exists())
            self.assertFalse((proj / "reports" / "工作报告.md").exists())

            # status 与 gate 子命令都能读到挂起的门禁
            code, out, _ = H.run_cli(["status", "--project", "demo", "--json"])
            st = H.json_out(out)
            self.assertTrue(st["awaiting_gate"])
            self.assertFalse(st["finished"])
            self.assertIn("门禁暂停", st["last_node"])
            code, out, err = H.run_cli(["gate", "--project", "demo", "--json"])
            self.assertEqual(code, 0, err)
            self.assertTrue(H.json_out(out)["awaiting_gate"])

            # 裸 resume 不放行门禁：退出码 2，checkpoint 仍停在门禁
            code, _out, _err = H.run_cli(["resume", "--project", "demo"])
            self.assertEqual(code, 2)
            self.assertFalse((proj / "supervisor" / "计划书.md").exists())

            # 已暂停的 thread 不能再 run 新建
            code, _out, _err = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "methylation",
            ])
            self.assertEqual(code, 2)

            # 明确放行 + 选定口径 → 跑完 exit 0
            code, out, err = H.run_cli([
                "resume", "--project", "demo", "--decision", "approve",
                "--rationale", "客户确认东亚人群", "--answer", "人群来源=EAS",
            ])
            self.assertEqual(code, 0, f"放行恢复失败：{err}\n{out}")

            state = H.state_of(tmp_path / "state")
            self.assertEqual(state["requirement"]["ambiguities"], [])
            items = {i["key"]: i for i in state["requirement"]["items"]}
            self.assertEqual(items["人群来源"]["value"], "EAS")
            self.assertEqual(items["人群来源"]["source"], "用户决策")

            code, out, _ = H.run_cli(["status", "--project", "demo", "--json"])
            st3 = H.json_out(out)
            self.assertTrue(st3["finished"])
            self.assertFalse(st3["awaiting_gate"])
            self.assertFalse(st3["blocked"])
            self.assertEqual(st3["blockers"], [])
            self.assertEqual(st3["pending_questions"], [])
            gate_rec = next(g for g in st3["gates"] if g["kind"] == "需求口径")
            self.assertEqual(gate_rec["answer"], "approve")
            self.assertIn("客户确认东亚人群", gate_rec["rationale"])
            self.assertTrue((proj / "supervisor" / "门禁-需求口径.md").is_file())
            self.assertTrue((proj / "reports" / "工作报告.md").is_file())
            req_doc = (proj / "supervisor" / "需求表.md").read_text(encoding="utf-8")
            self.assertIn("| 人群来源 | EAS | 用户决策 | 是 |", req_doc)
            self.assertIn("门禁放行口径说明", items)

            # 不在门禁暂停状态给 --decision → 拒绝（退出码 2），不误投
            code, _out, _err = H.run_cli(["resume", "--project", "demo", "--decision", "approve"])
            self.assertEqual(code, 2)
            # 正常跑完的 thread 裸 resume 仍是幂等成功（和业务阻断区分开）
            code, out, err = H.run_cli(["resume", "--project", "demo"])
            self.assertEqual(code, 0)
            self.assertIn("已经跑完", err + out)

    def test_abort_alias_maps_to_reject(self) -> None:
        from bioinfo_team.nodes.gate import normalize_decision

        self.assertEqual(normalize_decision("abort"), "reject")
        self.assertEqual(normalize_decision("approve"), "approve")

    def test_reject_terminates_blocked_and_plain_resume_cannot_bypass(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)

        with H.env(**H.standard_env(tmp_path, script="ambiguous.toml")):
            code, _out, err = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "methylation",
            ])
            self.assertEqual(code, 3, err)

            code, _out, err = H.run_cli([
                "resume", "--project", "demo", "--decision", "reject", "--rationale", "口径未定先终止",
            ])
            self.assertEqual(code, 1, f"reject 应走业务阻断退出码 1：{err}")
            self.assertFalse((proj / "reports" / "工作报告.md").exists())
            self.assertTrue((proj / "reports" / "工作报告-未完成.md").is_file())
            self.assertFalse((proj / "supervisor" / "计划书.md").exists())

            code, out, _ = H.run_cli(["status", "--project", "demo", "--json"])
            st = H.json_out(out)
            self.assertTrue(st["blocked"])
            self.assertTrue(st["finished"])
            self.assertIn("gate_rejected:需求口径", st["blockers"])

            before = (proj / "reports" / "工作报告-未完成.md").read_bytes()
            code, out, err = H.run_cli(["resume", "--project", "demo"])
            self.assertEqual(code, 1, f"普通 resume 不能绕过业务阻断：{out}\n{err}")
            self.assertIn("业务阻断", err + out)
            self.assertNotIn("已经跑完", err + out)
            self.assertEqual((proj / "reports" / "工作报告-未完成.md").read_bytes(), before)
            self.assertFalse((proj / "supervisor" / "计划书.md").exists())

    def test_revise_partial_reinterrupts_remaining_then_approve(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)

        with H.env(**H.standard_env(tmp_path, script="gate_two_ambiguities.toml")):
            code, _out, err = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "methylation",
            ])
            self.assertEqual(code, 3, err)

            code, out, err = H.run_cli([
                "resume", "--project", "demo", "--decision", "revise",
                "--rationale", "先定人群", "--answer", "人群来源=EAS",
            ])
            self.assertEqual(code, 3, f"revise 后仍有剩余歧义应再暂停：{err}\n{out}")
            code, out, _ = H.run_cli(["status", "--project", "demo", "--json"])
            st_mid = H.json_out(out)
            self.assertTrue(st_mid["awaiting_gate"])
            self.assertFalse(st_mid["finished"])
            question = st_mid["pending_gate"]["question"]
            self.assertIn("比较方式", question)
            self.assertNotIn("人群来源", question)
            state_mid = H.state_of(tmp_path / "state")
            items_mid = {i["key"]: i["value"] for i in state_mid["requirement"]["items"]}
            self.assertEqual(items_mid.get("人群来源"), "EAS")
            self.assertEqual(st_mid["pending_questions"], ["ambiguity:比较方式"])

            code, out, err = H.run_cli([
                "resume", "--project", "demo", "--decision", "approve",
                "--rationale", "两组两两比较", "--answer", "比较方式=两两比较",
            ])
            self.assertEqual(code, 0, f"第二次放行失败：{err}\n{out}")
            state_end = H.state_of(tmp_path / "state")
            items_end = {i["key"]: i["value"] for i in state_end["requirement"]["items"]}
            self.assertEqual(items_end.get("人群来源"), "EAS")
            self.assertEqual(items_end.get("比较方式"), "两两比较")
            self.assertEqual(state_end["requirement"]["ambiguities"], [])

    def test_invalid_gate_answer_rejected_and_gate_kept(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)

        with H.env(**H.standard_env(tmp_path, script="ambiguous.toml")):
            H.run_cli(["run", "--project", "demo", "--root", str(proj), "--type", "methylation"])
            for extra in (
                ["--decision", "随便看看"],
                ["--rationale", "没给决定"],
                ["--gate-answer", "not-json"],
            ):
                code, _out, _err = H.run_cli(["resume", "--project", "demo", *extra])
                self.assertEqual(code, 2, (extra, code))
            code, out, _ = H.run_cli(["status", "--project", "demo", "--json"])
            self.assertTrue(H.json_out(out)["awaiting_gate"])

            # gate 子命令也能提交放行答复
            code, out, err = H.run_cli([
                "gate", "--project", "demo", "--decision", "approve", "--answer", "人群来源=EUR",
            ])
            self.assertEqual(code, 0, f"gate 子命令放行失败：{err}\n{out}")
            self.assertFalse(H.state_of(tmp_path / "state")["requirement"]["ambiguities"])


class DoubtGateGraphTest(unittest.TestCase):
    def test_doubt_gate_main_graph_approve_and_reject(self) -> None:
        for decision, expected_exit in (("approve", 0), ("reject", 1)):
            with self.subTest(decision=decision):
                tmp = H.tmpdir()
                self.addCleanup(tmp.cleanup)
                tmp_path = Path(tmp.name)
                proj = H.copy_project(tmp_path)
                state_dir = tmp_path / "state"
                thread_id = f"proj:doubt-{decision}"
                env = H.standard_env(tmp_path, script="e2e.toml")

                with H.env(**env):
                    ctx1 = _build_ctx(state_dir, proj, "gwas", "e2e.toml", "run")
                    store = checkpointer.open_store(state_dir)
                    try:
                        graph = graph_main.build_graph(ctx=ctx1, checkpointer=store.saver)
                        config = {"configurable": {"thread_id": thread_id}, "recursion_limit": 80}
                        out1 = graph.invoke({
                            "blockers": [],
                            "gate_requests": [{
                                "id": "d1", "kind": "疑点", "question": "样本表有 2 行重复编号",
                                "evidence": "line 3/4 同编号", "stage_id": "stage1",
                            }],
                        }, config)
                    finally:
                        store.close()

                self.assertIn("__interrupt__", out1)
                peek = runner.status_dict(thread_id, state_dir=state_dir)
                self.assertTrue(peek["awaiting_gate"])
                self.assertEqual(peek["pending_gate"]["kind"], "疑点")
                self.assertIn("重复编号", peek["pending_gate"]["question"])
                self.assertFalse((proj / "supervisor" / "门禁-疑点.md").exists(), "interrupt 前绝不能写文件")
                self.assertFalse((proj / "supervisor" / "计划书.md").exists(), "门禁未放行前不能跑 plan_stages")

                with H.env(**env):
                    ctx2 = _build_ctx(state_dir, proj, "gwas", "e2e.toml", "resume")
                    res = runner.execute(
                        ctx2, thread_id=thread_id, resume=True,
                        gate_answer={"decision": decision, "rationale": "人工裁定"},
                    )
                self.assertEqual(res.exit_code, expected_exit, res.message)
                self.assertTrue((proj / "supervisor" / "门禁-疑点.md").is_file())

                st_end = runner.status_dict(thread_id, state_dir=state_dir)
                self.assertFalse(st_end["awaiting_gate"])
                self.assertEqual(len(st_end["gates"]), 1)
                self.assertEqual(st_end["gates"][0]["answer"], decision)
                if decision == "approve":
                    self.assertTrue((proj / "reports" / "工作报告.md").is_file())
                else:
                    self.assertIn("gate_rejected:疑点", st_end["blockers"])
                    self.assertTrue((proj / "reports" / "工作报告-未完成.md").is_file())
                    with H.env(**env):
                        ctx3 = _build_ctx(state_dir, proj, "gwas", "e2e.toml", "resume")
                        again = runner.execute(ctx3, thread_id=thread_id, resume=True)
                    self.assertEqual(again.exit_code, 1)
                    self.assertIn("业务阻断", again.message)


class TransportResumeTest(unittest.TestCase):
    def test_plan_stages_transient_timeout_resume_without_rerunning_upstream(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        shared_log: list[str] = []
        fired: dict[str, bool] = {}
        fail_rule = lambda req: getattr(req, "node", "") == "plan_stages"

        with H.env(**H.standard_env(tmp_path, script="e2e.toml")):
            with _patch_flaky(fail_rule, shared_log, fired):
                code, out, err = H.run_cli([
                    "run", "--project", "demo", "--root", str(proj), "--type", "gwas", "--json",
                ])
            self.assertEqual(code, 1, f"传输耗尽应退出 1：{err}\n{out}")
            payload = H.json_out(out)
            self.assertIn("TransientModelError", payload["message"])
            self.assertFalse(payload["blocked"])
            self.assertFalse((proj / "reports" / "工作报告-未完成.md").exists())
            self.assertFalse((proj / "reports" / "工作报告.md").exists())

            log_before = len(shared_log)
            with _patch_flaky(fail_rule, shared_log, fired):
                code, out, err = H.run_cli(["resume", "--project", "demo", "--json"])
            self.assertEqual(code, 0, f"传输恢复后 resume 应跑完：{err}\n{out}")
            resume_nodes = [line.split(":")[0] for line in shared_log[log_before:]]
            self.assertIn("plan_stages", resume_nodes)
            self.assertNotIn("requirement_parse", resume_nodes)
            self.assertTrue((proj / "reports" / "工作报告.md").is_file())

    def test_audit_inspect_transient_timeout_not_business_block_and_subgraph_resumes(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        shared_log: list[str] = []
        fired: dict[str, bool] = {}
        fail_rule = lambda req: (
            getattr(req, "node", "") == "audit_step_inspect"
            and getattr(req, "stage_id", "") == "stage1"
            and int(getattr(req, "turn", 0) or 0) == 1
        )

        with H.env(**H.standard_env(tmp_path, script="audit_pass.toml")):
            with _patch_flaky(fail_rule, shared_log, fired):
                code, out, err = H.run_cli([
                    "run", "--project", "demo", "--root", str(proj), "--type", "gwas", "--json",
                ])
            self.assertEqual(code, 1, f"审核内传输耗尽应退出 1：{err}\n{out}")
            payload = H.json_out(out)
            self.assertIn("TransientModelError", payload["message"])
            self.assertFalse(payload["blocked"])
            self.assertFalse((proj / "reports" / "工作报告-未完成.md").exists())
            state1 = H.state_of(tmp_path / "state")
            self.assertEqual(state1.get("blockers") or [], [], f"传输异常绝不能写业务 blockers：{state1.get('blockers')}")
            self.assertNotEqual((state1.get("stage_runtime") or {}).get("status"), "blocked")

            # 恢复时：主图从 audit_step 继续（不重跑 executor/plan），审核子图从 inspect 继续（不重跑 open_brief）
            log_before = len(shared_log)
            orig_open_brief = audit_nodes.open_brief
            brief_calls: list = []

            def spy_open_brief(state, cfg):
                brief_calls.append((getattr(cfg, "family", ""), getattr(cfg, "stage_id", "")))
                return orig_open_brief(state, cfg)

            with _patch_flaky(fail_rule, shared_log, fired):
                with mock.patch.object(audit_nodes, "open_brief", new=spy_open_brief):
                    code, out, err = H.run_cli(["resume", "--project", "demo", "--json"])
            self.assertEqual(code, 0, f"审核传输异常恢复应跑完：{err}\n{out}")
            resume_nodes = [line.split(":")[0] for line in shared_log[log_before:]]
            self.assertIn("audit_step_inspect", resume_nodes)
            self.assertNotIn("requirement_parse", resume_nodes)
            self.assertNotIn("plan_stages", resume_nodes)
            self.assertFalse(
                any(line.startswith("executor:stage1:") for line in shared_log[log_before:]),
                f"已完成的 stage1 执行体不该重跑，实际恢复调用：{shared_log[log_before:]}",
            )
            self.assertNotIn(("step", "stage1"), brief_calls, f"stage1 审核子图恢复不该重跑 open_brief：{brief_calls}")

            code, out, _ = H.run_cli(["status", "--project", "demo", "--json"])
            st2 = H.json_out(out)
            self.assertTrue(st2["finished"])
            self.assertFalse(st2["blocked"])
            self.assertEqual(st2["final_verdict"], "通过")


class GraphSpecTest(unittest.TestCase):
    def test_graph_spec_and_mermaid_contain_new_gates(self) -> None:
        spec = graph_main.graph_spec()
        names = {n["name"] for n in spec["nodes"]}
        self.assertIn("requirement_gate", names)
        self.assertIn("doubt_gate", names)
        self.assertEqual(spec["graph_version"], "m2-lite-gates")
        mermaid = graph_main.mermaid()
        self.assertIn("requirement_gate", mermaid)
        self.assertIn("doubt_gate", mermaid)


if __name__ == "__main__":
    unittest.main()

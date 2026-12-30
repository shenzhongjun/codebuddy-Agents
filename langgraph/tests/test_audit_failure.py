"""C9 失败可见（审核失败）+ C11 额度闸门。

C9：剧本缺格 / 审核模型报错 / brief 非法 → audit_failed:<family>:<stage>:<round>、阶段 blocked、
    退出码 1、不产生"通过"报告。
C11（M0 起改口径）：provider 不是 mock 时不再有"P2 不接真审核"总闸；
    真 provider 在 socket 被拦时仍然必须**响亮失败**（退出码 1、不写"已完成"工作报告），不许伪装成功。
"""

from __future__ import annotations

import socket
import unittest
from pathlib import Path

import _p1_harness as H

from bioinfo_team.audit import brief as brief_mod
from bioinfo_team.audit import verdict as verdict_mod
from bioinfo_team.graph.audit import nodes as audit_nodes


class AuditFailureCase(unittest.TestCase):
    def _run(self, script: str) -> tuple[int, str, Path, dict]:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        with H.env(**H.standard_env(tmp_path, script=script)):
            code, _out, err = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "gwas",
            ])
            state = H.state_of(tmp_path / "state")
        return code, err, proj, state

    def test_script_gap_is_audit_failed(self) -> None:
        code, err, proj, state = self._run("audit_gap.toml")
        self.assertEqual(code, 1, f"剧本缺格必须退出 1：{err}")
        self.assertEqual(state["stage_runtime"]["status"], "blocked")
        blockers = [item for item in state["blockers"] if not item.startswith("ambiguity:")]
        self.assertIn("audit_failed:step:stage1:1", blockers)
        self.assertIn("audit", err)
        names = {path.name for path in (proj / "reports").iterdir() if path.is_file()}
        self.assertNotIn("工作报告.md", names)
        self.assertFalse(any(name.startswith("审核1-") for name in names), "审核失败不该留下审核报告")

    def test_model_error_is_audit_failed(self) -> None:
        code, err, proj, state = self._run("audit_fail.toml")
        self.assertEqual(code, 1, f"审核模型报错必须退出 1：{err}")
        blockers = [item for item in state["blockers"] if not item.startswith("ambiguity:")]
        self.assertIn("audit_failed:step:stage1:1", blockers)
        self.assertIn("ModelError", err)
        self.assertFalse((proj / "reports" / "工作报告.md").exists())

    def test_escalate_blocks_and_is_never_pass(self) -> None:
        """MF-5：升级不得当通过 → blocked + 退出码 1 + blocker escalate:<stage>。"""
        code, err, proj, state = self._run("audit_escalate.toml")
        self.assertEqual(code, 1, f"升级必须退出 1：{err}")
        self.assertEqual(state["stage_runtime"]["status"], "blocked")
        blockers = [item for item in state["blockers"] if not item.startswith("ambiguity:")]
        self.assertIn("escalate:stage1", blockers)
        self.assertNotIn("final_audit", state, "升级不该走到终审")

        names = {path.name for path in (proj / "reports").iterdir() if path.is_file()}
        self.assertNotIn("工作报告.md", names, "升级时不许有收工报告")
        self.assertIn("工作报告-未完成.md", names)
        audit_report = (proj / "reports" / "审核1-stage1-r1.md").read_text(encoding="utf-8")
        self.assertIn("升级", audit_report.splitlines()[0], "审核报告结论段要写升级")
        self.assertIn("人工裁定", audit_report)

    def test_final_escalate_blocks(self) -> None:
        """M-3：终审 verdict=升级 → 退出 1、blocked、escalate:final、没有收工报告。"""
        code, err, proj, state = self._run("audit_final_escalate.toml")
        self.assertEqual(code, 1, f"终审升级必须退出 1：{err}")
        self.assertEqual(state["stage_runtime"]["status"], "blocked")
        self.assertIn("escalate:final", state["blockers"])
        self.assertEqual(state["final_audit"]["verdict"], "升级")

        names = {path.name for path in (proj / "reports").iterdir() if path.is_file()}
        self.assertNotIn("工作报告.md", names)
        self.assertIn("工作报告-未完成.md", names)
        final_report = (proj / "reports" / "审核2-r1.md").read_text(encoding="utf-8")
        self.assertIn("升级", final_report.splitlines()[0])

    def test_verdict_reject_without_findings_is_failure(self) -> None:
        with self.assertRaises(verdict_mod.VerdictError):
            verdict_mod.normalize({"verdict": "打回", "findings": [], "evidence": ["x"]})
        with self.assertRaises(verdict_mod.VerdictError):
            verdict_mod.normalize({"verdict": "随便", "findings": ["x"], "evidence": ["x"]})

    def test_illegal_brief_is_audit_failed(self) -> None:
        """brief 里带黑名单路径（派活简报）→ 审核根本没开始跑，判 audit_failed。"""
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        with H.env(**H.standard_env(tmp_path, script="audit_pass.toml")):
            from bioinfo_team.runtime import runner

            ctx = runner.RunContext.build(
                project_name="demo", project_type="gwas", project_root=proj,
                provider="mock", script_path=H.MOCK_DIR / "audit_pass.toml",
                state_dir=tmp_path / "state", repo_root=H.REPO_ROOT,
                manifest_path=None, mode="fresh", force=True, crash_after=None,
            )
            state = {
                "project": {"name": "demo", "root": str(proj), "type": "gwas"},
                "plan": {
                    "stages": [{
                        "stage_id": "stage1", "name": "质控",
                        "baseline_refs": ["supervisor/计划书.md"],
                        "script_paths": [], "expected_artifacts": ["reports/stage1.md"],
                        "checklist": ["样本数复核"],
                    }],
                    "cursor": 0,
                },
                "stage_runtime": {"stage_id": "stage1", "round": 1, "status": "done", "blockers": []},
                "executor_claims": {},
                "blockers": [],
            }
            update = audit_nodes.audit_step_node(state, ctx)

        self.assertEqual(update["stage_runtime"]["status"], "blocked")
        self.assertEqual(update["blockers"], ["audit_failed:step:stage1:1"])
        self.assertNotIn("audit_runs", update, "失败的审核不台账")
        with self.assertRaises(brief_mod.BriefError):
            brief_mod.normalize({
                "baseline_paths": ["supervisor/计划书.md"],
                "target_dir": "reports/",
                "step_checklist": ["x"],
                "project_type": "gwas",
            })


class QuotaGateCase(unittest.TestCase):
    def test_real_provider_without_network_fails_loudly(self) -> None:
        """M0 已移除"P2 不接真审核"总闸，真 provider 放行；这里守的是"零网络必须响亮失败"。"""
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        models = tmp_path / "models.toml"
        models.write_text(
            "[defaults]\nprovider = \"openai_compat\"\n\n"
            "[slots.supervisor]\nmodel = \"fake-model\"\nbase_url = \"http://127.0.0.1:9/v1\"\n"
            "[slots.executor]\nmodel = \"fake-model\"\nbase_url = \"http://127.0.0.1:9/v1\"\n"
            "[slots.audit-step]\nmodel = \"fake-model\"\nbase_url = \"http://127.0.0.1:9/v1\"\n"
            "[slots.audit-final]\nmodel = \"fake-model\"\nbase_url = \"http://127.0.0.1:9/v1\"\n",
            encoding="utf-8",
        )
        env = H.standard_env(tmp_path)
        env["BIOINFO_TEAM_PROVIDER"] = "openai_compat"
        env["BIOINFO_TEAM_API_KEY"] = "sk-TEST-ONLY-NOT-REAL"
        env["BIOINFO_TEAM_MODELS_CONFIG"] = str(models)
        env["BIOINFO_TEAM_BASE_URL"] = "http://127.0.0.1:9/v1"

        original_socket = socket.socket
        original_create = socket.create_connection
        original_resolve = socket.getaddrinfo

        def _boom(*args, **kwargs):
            raise RuntimeError("测试期禁止联网：C11 要求零网络")

        socket.socket = _boom  # type: ignore[assignment]
        socket.create_connection = _boom  # type: ignore[assignment]
        socket.getaddrinfo = _boom  # type: ignore[assignment]
        try:
            with H.env(**env):
                code, _out, err = H.run_cli([
                    "run", "--project", "demo", "--root", str(proj), "--type", "gwas",
                ])
        finally:
            socket.socket = original_socket  # type: ignore[assignment]
            socket.create_connection = original_create  # type: ignore[assignment]
            socket.getaddrinfo = original_resolve  # type: ignore[assignment]

        self.assertEqual(code, 1, err)
        self.assertIn("测试期禁止联网", err, "失败原因必须是连不上端点，而不是悄悄走了别的路径")
        self.assertNotIn("P2 不接真审核", err, "M0 起这道总闸已移除，不许再出现")
        self.assertFalse((proj / "reports" / "工作报告.md").exists(), "零网络下不许产出'已完成'报告")


if __name__ == "__main__":
    unittest.main()

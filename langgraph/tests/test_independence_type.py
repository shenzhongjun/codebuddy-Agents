"""C2 独立性-类型：简报恰四键、审核图状态无 claims、invoke 入参键集合恰 {"brief"}。"""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest import mock

import _p1_harness as H

from bioinfo_team.audit import brief as brief_mod
from bioinfo_team.graph.audit import nodes as audit_nodes
from bioinfo_team.runtime import projection
from bioinfo_team.runtime.state import FinalAuditState, StepAuditState

BRIEF_KEYS = {"baseline_paths", "target_dir", "step_checklist", "project_type"}


def _ctx(tmp_path: Path, root: Path, script: str = "audit_pass.toml"):
    from bioinfo_team.runtime import runner

    return runner.RunContext.build(
        project_name="demo",
        project_type="gwas",
        project_root=root,
        provider="mock",
        script_path=H.MOCK_DIR / script,
        state_dir=tmp_path / "state",
        repo_root=H.REPO_ROOT,
        manifest_path=None,
        mode="fresh",
        force=True,
        crash_after=None,
    )


class BriefTypeCase(unittest.TestCase):
    def test_projection_briefs_have_exactly_four_keys(self) -> None:
        state = {
            "project": {"name": "demo", "root": "/tmp/x", "type": "gwas"},
            "plan": {"stages": [{"stage_id": "stage1", "baseline_refs": ["inputs/a.tsv"],
                                 "checklist": ["c1"]}], "cursor": 1},
            "executor_claims": {"stage1": {"abs_paths": ["reports/stage1.md"],
                                           "self_check": {}, "open_issues": []}},
        }
        self.assertEqual(set(projection.audit_brief(state)), BRIEF_KEYS)
        self.assertEqual(set(projection.final_brief(state)), BRIEF_KEYS)
        self.assertNotIn("claims", projection.render(projection.audit_brief(state)))

    def test_audit_state_schemas_have_no_claims(self) -> None:
        for schema in (StepAuditState, FinalAuditState):
            fields = set(schema.__annotations__)
            self.assertNotIn("executor_claims", fields, f"{schema.__name__} 不许有 claims 字段")
            self.assertNotIn("claims", fields)
            self.assertIn("brief", fields)

    def test_brief_rejects_extra_or_missing_keys(self) -> None:
        good = {
            "baseline_paths": ["inputs/ref-gwas.tsv"],
            "target_dir": "reports/",
            "step_checklist": ["样本数复核"],
            "project_type": "gwas",
        }
        self.assertEqual(brief_mod.normalize(good), good)

        with self.assertRaises(brief_mod.BriefError):
            brief_mod.normalize({**good, "executor_claims": {"abs_paths": ["x"]}})
        for key in BRIEF_KEYS:
            broken = {k: v for k, v in good.items() if k != key}
            with self.assertRaises(brief_mod.BriefError):
                brief_mod.normalize(broken)


class InvokeKeysCase(unittest.TestCase):
    def test_subgraph_invoke_payload_is_only_brief(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        captured: dict[str, object] = {}

        with H.env(**H.standard_env(tmp_path, script="audit_pass.toml")):
            ctx = _ctx(tmp_path, proj)
            from bioinfo_team.graph.audit import step as step_mod

            original = step_mod.build_step_graph

            def spy(cfg, saver=None):
                graph = original(cfg, saver=saver)

                class _Spy:
                    def get_state(self, config):
                        return graph.get_state(config)

                    def invoke(self, payload, config):
                        captured["keys"] = set(payload)
                        captured["payload"] = payload
                        return graph.invoke(payload, config)

                return _Spy()

            brief = {
                "baseline_paths": ["inputs/ref-gwas.tsv"],
                "target_dir": "reports/",
                "step_checklist": ["样本数复核"],
                "project_type": "gwas",
            }
            with mock.patch.object(step_mod, "build_step_graph", spy):
                result = audit_nodes.run_audit("step", brief, ctx=ctx, stage_id="stage1", round_no=1)

        self.assertEqual(captured.get("keys"), {"brief"}, f"审核图只准收 brief，实际 {captured.get('keys')}")
        self.assertEqual(set((captured.get("payload") or {})["brief"]), BRIEF_KEYS)
        self.assertEqual(result["verdict"], "通过")
        self.assertTrue(result["report_path"].endswith("审核1-stage1-r1.md"))


if __name__ == "__main__":
    unittest.main()

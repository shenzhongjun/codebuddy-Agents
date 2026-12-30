"""NF-1：审核复用必须同时对上 brief / 主库 run 身份 / run 命名空间，否则作废重审。

三个场景：
1. 主库被挪走重建（`mv checkpoints.sqlite xx.bak`）→ 审核库里旧"通过/升级"一律不能复用；
2. 换了 brief（同一 thread）→ 旧结论作废，真重审；
3. doctor 能报出 stale 审核 thread（两库没一起迁移时给明确提示，而不是静默）。
"""

from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from unittest import mock

import _p1_harness as H

from bioinfo_team.audit import brief as brief_mod
from bioinfo_team.graph.audit import nodes as audit_nodes
from bioinfo_team.runtime import checkpointer, projection, runner


def _project_state(root: Path, baseline: str) -> dict:
    return {
        "project": {"name": "demo", "root": str(root), "type": "gwas"},
        "plan": {"stages": [{
            "stage_id": "stage1", "name": "质控",
            "baseline_refs": [baseline], "script_paths": [],
            "expected_artifacts": ["reports/stage1.md"], "checklist": ["样本数复核"],
        }], "cursor": 0},
        "stage_runtime": {"stage_id": "stage1", "round": 1, "status": "done", "blockers": []},
        "executor_claims": {},
        "handoff_checks": [{"stage_id": "stage1", "round": 1, "ok": True, "missing": []}],
        "blockers": [],
        "report_paths": {},
    }


class StaleAuditCase(unittest.TestCase):
    def test_moved_main_db_does_not_reuse_audit_verdict(self) -> None:
        """审核员的复现：跑一轮 → mv 主库 → 重跑，不得 reused、不得 exit 0。"""
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        state_dir = tmp_path / "state"
        with H.env(**H.standard_env(tmp_path, script="audit_escalate.toml")):
            code1, _out1, err1 = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "gwas",
            ])
            self.assertEqual(code1, 1, err1)
            first_state = H.state_of(state_dir)
            first_instance = first_state["run"]["instance"]
            thread = H.audit_thread(state_dir, "::step:stage1::r1")
            first_values = H.audit_values(state_dir, thread)
            self.assertEqual(first_values["verdict"], "升级")

        # 把主库挪走（审核库留着）——这正是"两库没一起迁移"的现场
        (state_dir / "checkpoints.sqlite").rename(state_dir / "checkpoints.sqlite.bak")

        with H.env(**H.standard_env(tmp_path, script="audit_escalate.toml")):
            code2, _out2, err2 = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "gwas",
            ])
            self.assertEqual(code2, 1, f"重新跑仍然是升级阻断，绝不能变成 0：{err2}")
            second_state = H.state_of(state_dir)
            second_values = H.audit_values(state_dir, thread)

        self.assertNotEqual(second_state["run"]["instance"], first_instance,
                            "主库重建后 run 实例号必须变")
        self.assertEqual(second_values["main_instance"], second_state["run"]["instance"],
                         "审核存档要重写成新主库的实例号（说明真重审了，不是复用）")
        self.assertEqual(second_values["verdict"], "升级")
        self.assertEqual(second_state["stage_runtime"]["status"], "blocked")
        self.assertIn("escalate:stage1", second_state["blockers"])
        self.assertFalse((proj / "reports" / "工作报告.md").is_file())
        self.assertTrue((proj / "reports" / "工作报告-未完成.md").is_file())

    def test_changed_brief_forces_reauth(self) -> None:
        """同一 thread、换一份 brief（基线路径不同）→ 旧结论必须作废重审。"""
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        state_dir = tmp_path / "state"
        with H.env(**H.standard_env(tmp_path, script="audit_pass.toml")):
            ctx = runner.RunContext.build(
                project_name="demo", project_type="gwas", project_root=proj,
                provider="mock", script_path=H.MOCK_DIR / "audit_pass.toml",
                state_dir=state_dir, repo_root=H.REPO_ROOT,
                manifest_path=None, mode="fresh", force=True, crash_after=None,
            )
            ctx.parent_thread = "proj:demo"
            ctx.run_no = 1
            ctx.run_instance = "token-A"

            first = audit_nodes.audit_step_node(_project_state(proj, "inputs/ref-gwas.tsv"), ctx)
            self.assertEqual(first["audit_runs"][0]["verdict"], "通过")
            thread = H.audit_thread(state_dir, "::step:stage1::r1")
            before = H.audit_values(state_dir, thread)
            self.assertEqual(before["main_instance"], "token-A")

            # 换 brief：基线换成另一个文件（内容不同 → 四键指纹不同）
            new_state = _project_state(proj, "inputs/notes.md")
            new_brief = brief_mod.normalize(
                projection.audit_brief(new_state), root=proj
            )
            expected_sha = brief_mod.sha256_of(new_brief)
            self.assertNotEqual(before["brief_sha256"], expected_sha)

            with mock.patch.object(projection, "audit_brief", lambda _state: new_brief):
                second = audit_nodes.audit_step_node(new_state, ctx)

            after = H.audit_values(state_dir, thread)
        self.assertEqual(after["brief_sha256"], expected_sha, "旧结论要作废，换成新 brief 的指纹")
        self.assertEqual(second["audit_runs"][0]["brief_sha256"], expected_sha)

    def test_doctor_flags_stale_audit_threads(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        state_dir = tmp_path / "state"
        with H.env(**H.standard_env(tmp_path, script="audit_pass.toml")):
            code, _out, err = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "gwas",
            ])
            self.assertEqual(code, 0, err)
            self.assertEqual(checkpointer.audit_stale_threads(state_dir), [])

            (state_dir / "checkpoints.sqlite").rename(state_dir / "checkpoints.sqlite.bak")
            stale = checkpointer.audit_stale_threads(state_dir)
            self.assertEqual(len(stale), 4, f"主库挪走后审核库里 4 个 thread 都是 stale：{stale}")

            code_doc, out, _err = H.run_cli(["doctor"])
        self.assertNotEqual(code_doc, 0, "doctor 发现两库不一致要明确报错")
        self.assertIn("一致（双向）", out)
        self.assertIn("找不到对应 run", out)


if __name__ == "__main__":
    unittest.main()

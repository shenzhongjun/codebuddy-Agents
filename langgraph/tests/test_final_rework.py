"""C8 终审打回：指定 target_stage → 返工 → 重审 → 再终审；超过上限则 blocked。"""

from __future__ import annotations

import unittest
from pathlib import Path

import _p1_harness as H


class FinalReworkCase(unittest.TestCase):
    def test_one_final_rework_then_pass(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        with H.env(**H.standard_env(tmp_path, script="audit_final_reject.toml")):
            code, _out, err = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "gwas",
            ])
            self.assertEqual(code, 0, f"终审返工一轮后应通过：{err}")
            state = H.state_of(tmp_path / "state")
            threads = H.audit_threads(tmp_path / "state")

        rework = state["rework"]
        self.assertEqual(rework["family"], "final")
        self.assertEqual(rework["count"], 1, "final_rework 应为 1")
        self.assertEqual(rework["stage_id"], "stage1", "终审打回缺省回最后一个阶段")
        self.assertEqual(len(rework["scope"]), 1)

        finals = [item for item in threads if "::final::" in item]
        self.assertEqual(len(finals), 2, f"终审要审两轮：{finals}")
        self.assertTrue(any(item.endswith("r1") for item in finals))
        self.assertTrue(any(item.endswith("r2") for item in finals))
        self.assertTrue(any("::step:stage1::r2" in item for item in threads), "返工后要重跑逐步审核")

        names = {path.name for path in (proj / "reports").iterdir() if path.is_file()}
        self.assertIn("审核2-r1.md", names)
        self.assertIn("审核2-r2.md", names)
        self.assertIn("stage1_r2.md", names)
        self.assertEqual(state["final_audit"]["verdict"], "通过")

        verdicts = [(item["family"], item["round"], item["verdict"]) for item in state["audit_runs"]]
        self.assertIn(("final", 1, "打回"), verdicts)
        self.assertIn(("final", 2, "通过"), verdicts)

    def test_target_stage_is_last_stage_in_three_stage_plan(self) -> None:
        """MF-6：三阶段夹具，"最后阶段"可区分，明确断言 target_stage=stage3。"""
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        with H.env(**H.standard_env(tmp_path, script="audit_final_reject3.toml")):
            code, _out, err = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "gwas",
            ])
            self.assertEqual(code, 0, f"三阶段终审返工一轮后应通过：{err}")
            state = H.state_of(tmp_path / "state")
            threads = H.audit_threads(tmp_path / "state")

        rework = state["rework"]
        self.assertEqual(rework["family"], "final")
        self.assertEqual(rework["count"], 1)
        self.assertEqual(rework["stage_id"], "stage3", "终审打回要回最后一个阶段")
        self.assertEqual(rework["scope"], ["终审第 1 轮：显著位点表缺注释版本"])

        names = {path.name for path in (proj / "reports").iterdir() if path.is_file()}
        self.assertIn("stage3_r2.md", names, "返工的应当是 stage3")
        self.assertNotIn("stage1_r2.md", names, "stage1 不该被返工")
        self.assertNotIn("stage2_r2.md", names, "stage2 不该被返工")

        step_rounds = sorted(item.split("::")[-1] for item in threads if "::step:stage3::" in item)
        self.assertEqual(step_rounds, ["r1", "r2"], "只该重审 stage3")
        self.assertEqual(len([item for item in threads if "::final::" in item]), 2)
        self.assertEqual(state["final_audit"]["verdict"], "通过")

    def test_final_rework_exhausted(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        with H.env(**H.standard_env(tmp_path, script="audit_final_loop.toml")):
            code, _out, err = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "gwas",
            ])
            self.assertEqual(code, 1, f"终审连打 3 轮必须退出 1：{err}")
            state = H.state_of(tmp_path / "state")

        self.assertEqual(state["stage_runtime"]["status"], "blocked")
        blockers = [item for item in state["blockers"] if not item.startswith("ambiguity:")]
        self.assertIn("final_rework_exhausted", blockers)
        self.assertEqual(state["rework"]["count"], 2, "只允许返工 2 次")

        names = {path.name for path in (proj / "reports").iterdir() if path.is_file()}
        self.assertNotIn("工作报告.md", names)
        self.assertIn("工作报告-未完成.md", names)
        for name in sorted(item for item in names if item.startswith("审核2-")):
            text = (proj / "reports" / name).read_text(encoding="utf-8")
            self.assertIn("打回", text.splitlines()[0], f"{name} 不该是'通过'")


if __name__ == "__main__":
    unittest.main()

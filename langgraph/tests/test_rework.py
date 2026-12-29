"""C5 返工一轮 / C6 返工超限。

C5：第 1 轮打回 2 条、第 2 轮通过 → 执行体收到的返工范围恰这 2 条；rework.count=1；thread r1/r2；首发报告还在。
C6：连打 3 轮 → blocked、退出码 1、blockers 含 rework_exhausted、没有"通过"报告。
"""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest import mock

import _p1_harness as H

from bioinfo_team.nodes import executor as executor_mod
from bioinfo_team.runtime import projection


class ReworkOnceCase(unittest.TestCase):
    def test_c5_one_rework(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        seen: list[dict] = []
        real = executor_mod.executor

        def spy(state, ctx):
            view = projection.executor_view(state)
            seen.append({
                "stage_id": view["stage_id"],
                "status": str((state.get("stage_runtime") or {}).get("status", "")),
                "scope": list(view["rework_scope"]),
            })
            return real(state, ctx)

        with H.env(**H.standard_env(tmp_path, script="audit_reject.toml")):
            with mock.patch.object(executor_mod, "executor", spy):
                code, _out, err = H.run_cli([
                    "run", "--project", "demo", "--root", str(proj), "--type", "gwas",
                ])
            self.assertEqual(code, 0, f"返工一轮后应通过：{err}")
            state = H.state_of(tmp_path / "state")
            threads = H.audit_threads(tmp_path / "state")

        rework = state["rework"]
        self.assertEqual(rework["family"], "step")
        self.assertEqual(rework["stage_id"], "stage1")
        self.assertEqual(rework["count"], 1)
        scope = list(rework["scope"])
        self.assertEqual(len(scope), 2, f"返工范围应恰是那 2 条 findings：{scope}")
        self.assertIn("样本数复核", " ".join(scope))
        self.assertIn("位点数复核", " ".join(scope))

        # MF-6：在**调用执行体的那一刻**取证，不用最终 state 自证
        rounds = [item for item in seen if item["stage_id"] == "stage1"]
        self.assertEqual([item["status"] for item in rounds][:2], ["running", "rework"],
                         f"执行体调用时机：{rounds}")
        self.assertEqual(rounds[0]["scope"], [], "第 1 轮不该有返工范围")
        self.assertEqual(rounds[1]["scope"], scope, "第 2 轮执行体收到的必须恰是那 2 条 findings")

        self.assertEqual(len(state["rework_history"]), 1)
        self.assertEqual(state["rework_history"][0]["count"], 1)

        step_threads = [item for item in threads if "::step:stage1::" in item]
        self.assertEqual(len(step_threads), 2, f"两轮逐步审核该有两个 thread：{step_threads}")
        self.assertTrue(any(item.endswith("r1") for item in step_threads))
        self.assertTrue(any(item.endswith("r2") for item in step_threads))

        names = {path.name for path in (proj / "reports").iterdir() if path.is_file()}
        self.assertIn("stage1.md", names, "首发报告不许被覆盖或删除")
        self.assertIn("stage1_r2.md", names, "返工报告名要带 _r2")
        self.assertIn("审核1-stage1-r1.md", names)
        self.assertIn("审核1-stage1-r2.md", names)

        first = (proj / "reports" / "stage1.md").read_text(encoding="utf-8")
        self.assertIn("首发", first, "首发报告内容应当保持第 1 轮的样子")
        verdicts = [(item["family"], item["round"], item["verdict"]) for item in state["audit_runs"]]
        self.assertIn(("step", 1, "打回"), verdicts)
        self.assertIn(("step", 2, "通过"), verdicts)


class ReworkExhaustedCase(unittest.TestCase):
    def test_c6_three_rejects_block(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        with H.env(**H.standard_env(tmp_path, script="audit_reject_loop.toml")):
            code, _out, err = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "gwas",
            ])
            self.assertEqual(code, 1, f"连打 3 轮必须退出 1：{err}")
            state = H.state_of(tmp_path / "state")

        self.assertEqual(state["stage_runtime"]["status"], "blocked")
        blockers = [item for item in state["blockers"] if not item.startswith("ambiguity:")]
        self.assertIn("rework_exhausted:stage1", blockers)
        self.assertEqual(state["rework"]["count"], 2, "只允许返工 2 次，第 3 次打回就超限")

        verdicts = [item["verdict"] for item in state["audit_runs"] if item["family"] == "step"]
        self.assertEqual(verdicts, ["打回", "打回", "打回"])

        names = {path.name for path in (proj / "reports").iterdir() if path.is_file()}
        self.assertNotIn("工作报告.md", names, "阻断时不许有收工报告")
        self.assertIn("工作报告-未完成.md", names)
        for name in sorted(item for item in names if item.startswith("审核1-")):
            text = (proj / "reports" / name).read_text(encoding="utf-8")
            self.assertIn("打回", text.splitlines()[0], f"{name} 不该出现'通过'结论")


if __name__ == "__main__":
    unittest.main()

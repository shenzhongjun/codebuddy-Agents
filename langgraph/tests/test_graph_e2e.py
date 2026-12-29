"""B1 端到端 + B8 零改动。"""

from __future__ import annotations

import unittest

import _p1_harness as H


class GraphE2ECase(unittest.TestCase):
    def test_b1_e2e_reports_and_status(self) -> None:
        with H.tmpdir() as tmp:
            tmp_path = H.Path(tmp)
            proj = H.copy_project(tmp_path)
            with H.env(**H.standard_env(tmp_path)):
                code, out, err = H.run_cli([
                    "run", "--project", "demo", "--root", str(proj), "--type", "gwas",
                ])
                self.assertEqual(code, 0, f"run 失败：{err}")

            reports = sorted(path.name for path in (proj / "reports").iterdir() if path.is_file())
            self.assertEqual(reports, ["stage1.md", "stage2.md", "stage3.md", "工作报告.md"])

            supervisor = sorted(path.name for path in (proj / "supervisor").iterdir() if path.is_file())
            self.assertIn("需求表.md", supervisor)
            self.assertIn("计划书.md", supervisor)
            self.assertEqual(len([name for name in supervisor if name.startswith("派活-")]), 3)

            with H.env(**H.standard_env(tmp_path)):
                code, out, err = H.run_cli(["status", "--project", "demo", "--json"])
            self.assertEqual(code, 0, err)
            data = H.json_out(out)
            self.assertEqual(data["cursor"], 3)
            self.assertEqual(data["stages_total"], 3)
            self.assertEqual([row["status"] for row in data["stages"]], ["done", "done", "done"])
            self.assertGreaterEqual(data["artifacts"], 3)
            self.assertEqual(data["blockers"], [])
            self.assertFalse(data["blocked"])
            self.assertEqual(data["recursion_limit"], 80)

            report = (proj / "reports" / "工作报告.md").read_text(encoding="utf-8")
            self.assertIn("已完成", report.splitlines()[0])
            self.assertNotIn("未完成", report.splitlines()[0])

    def test_b8_zero_change(self) -> None:
        with H.tmpdir() as tmp:
            tmp_path = H.Path(tmp)
            proj = H.copy_project(tmp_path)
            repo_before = H.files_snapshot(H.REPO_ROOT)
            inputs_before = H.files_snapshot(proj / "inputs")
            scripts_before = H.files_snapshot(proj / "scripts")

            with H.env(**H.standard_env(tmp_path)):
                code, out, err = H.run_cli([
                    "run", "--project", "demo", "--root", str(proj), "--type", "gwas",
                ])
            self.assertEqual(code, 0, err)

            self.assertEqual(H.files_snapshot(H.REPO_ROOT), repo_before, "仓库文件被改动了")
            self.assertEqual(H.files_snapshot(proj / "inputs"), inputs_before, "inputs/ 被改动了")
            self.assertEqual(H.files_snapshot(proj / "scripts"), scripts_before, "scripts/ 被改动了")

            new_dirs = {path.name for path in proj.iterdir() if path.is_dir()} - {"inputs", "scripts"}
            self.assertEqual(new_dirs, {"reports", "supervisor", "workspace"})

    def test_ambiguity_does_not_block(self) -> None:
        with H.tmpdir() as tmp:
            tmp_path = H.Path(tmp)
            proj = H.copy_project(tmp_path)
            with H.env(**H.standard_env(tmp_path, script="ambiguous.toml")):
                code, out, err = H.run_cli([
                    "run", "--project", "demo", "--root", str(proj), "--type", "methylation",
                ])
                self.assertEqual(code, 0, f"歧义不该阻断：{err}")
                code, out, err = H.run_cli(["status", "--project", "demo", "--json"])
            data = H.json_out(out)
            self.assertEqual(len(data["pending_questions"]), 1)
            self.assertEqual(data["blockers"], [])
            requirement_doc = (proj / "supervisor" / "需求表.md").read_text(encoding="utf-8")
            self.assertIn("待用户确认", requirement_doc)
            self.assertIn("人群来源", requirement_doc)

    def test_mermaid_has_all_nodes(self) -> None:
        text = H.mermaid()
        for node in ("on_run_start", "requirement_parse", "plan_stages", "dispatch",
                     "executor", "validate_handoff", "next_stage", "write_report", "mark_blocked"):
            self.assertIn(node, text)
        self.assertIn("flowchart", text)


if __name__ == "__main__":
    unittest.main()

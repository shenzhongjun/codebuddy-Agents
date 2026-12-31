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

            # P2 起 reports/ 里多了审核报告（执行体 3 + 逐步审核 3 + 终审 1）+ 工作报告
            reports = {path.name for path in (proj / "reports").iterdir() if path.is_file()}
            self.assertEqual(reports, {
                "stage1.md", "stage2.md", "stage3.md",
                "审核1-stage1-r1.md", "审核1-stage2-r1.md", "审核1-stage3-r1.md",
                "审核2-r1.md", "工作报告.md",
            })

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
            # P2 起每段都要过逐步审核，状态是 audited（不再是 done）
            self.assertEqual([row["status"] for row in data["stages"]], ["audited", "audited", "audited"])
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

            new_dirs = {path.name for path in proj.iterdir() if path.is_dir()} - {"inputs", "scripts", "deliverable", "reference"}
            self.assertEqual(new_dirs, {"reports", "supervisor", "workspace"})

    def test_ambiguity_pauses_gate_then_resume_passes(self) -> None:
        # M2-lite 起歧义不再静默放行：先在 requirement_gate interrupt 暂停（退出码 3），
        # 用户明确给 --decision 后才放行；approve 后歧义 resolved、待确认为空。
        with H.tmpdir() as tmp:
            tmp_path = H.Path(tmp)
            proj = H.copy_project(tmp_path)
            with H.env(**H.standard_env(tmp_path, script="ambiguous.toml")):
                code, _out, err = H.run_cli([
                    "run", "--project", "demo", "--root", str(proj), "--type", "methylation", "--json",
                ])
                self.assertEqual(code, 3, f"歧义应先触发门禁暂停（退出码 3）：{err}")
                self.assertFalse((proj / "supervisor" / "计划书.md").exists())

                code, out, err = H.run_cli([
                    "resume", "--project", "demo", "--decision", "approve",
                    "--rationale", "客户确认东亚人群", "--answer", "人群来源=EAS",
                ])
                self.assertEqual(code, 0, f"放行后应跑完：{err}\n{out}")
                code, out, err = H.run_cli(["status", "--project", "demo", "--json"])
            data = H.json_out(out)
            self.assertEqual(data["pending_questions"], [])
            self.assertEqual(data["blockers"], [])
            self.assertFalse(data["awaiting_gate"])
            requirement_doc = (proj / "supervisor" / "需求表.md").read_text(encoding="utf-8")
            self.assertIn("| 人群来源 | EAS | 用户决策 | 是 |", requirement_doc)

    def test_mermaid_has_all_nodes(self) -> None:
        text = H.mermaid()
        for node in ("on_run_start", "requirement_parse", "plan_stages", "dispatch",
                     "executor", "validate_handoff", "next_stage", "write_report", "mark_blocked"):
            self.assertIn(node, text)
        self.assertIn("flowchart", text)


if __name__ == "__main__":
    unittest.main()

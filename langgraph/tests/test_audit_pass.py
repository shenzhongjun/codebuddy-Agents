"""C1 通过流：3 阶段各审一次 + 终审一次，退出码 0，报告齐套（7 份 + 工作报告）。"""

from __future__ import annotations

import unittest
from pathlib import Path

import _p1_harness as H

SECTIONS = ("## 结论", "## 依据", "## findings", "## 未验证项", "## 建议")


class AuditPassCase(unittest.TestCase):
    def test_c1_three_stages_all_audited(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        with H.env(**H.standard_env(tmp_path, script="audit_pass.toml")):
            code, out, err = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "gwas",
                "--reference", str(proj / "reference"),
            ])
            self.assertEqual(code, 0, f"通过流必须退出 0：{err}\n{out}")
            state = H.state_of(tmp_path / "state")
            status_code, status_out, status_err = H.run_cli(["status", "--project", "demo", "--json"])

        names = {path.name for path in (proj / "reports").iterdir() if path.is_file()}
        self.assertEqual(
            names,
            {
                "stage1.md", "stage2.md", "stage3.md",
                "审核1-stage1-r1.md", "审核1-stage2-r1.md", "审核1-stage3-r1.md",
                "审核2-r1.md",
                "工作报告.md",
            },
            f"报告不齐套：{sorted(names)}",
        )

        self.assertEqual(state["stage_runtime"]["status"], "audited")
        runs = state["audit_runs"]
        self.assertEqual([item["family"] for item in runs], ["step", "step", "step", "final"])
        self.assertEqual(sorted(item["stage_id"] for item in runs if item["family"] == "step"),
                         ["stage1", "stage2", "stage3"])
        self.assertTrue(all(item["verdict"] == "通过" for item in runs), runs)

        final = state["final_audit"]
        self.assertEqual(final["verdict"], "通过")
        self.assertEqual(final["numbers"], {}, "数值重算属 P4，numbers 必须留空")
        self.assertTrue(final["receipt_check"])
        self.assertTrue(all(final["receipt_check"].values()), "回执路径都该存在")
        self.assertTrue(final["requirement_matrix"], "需求覆盖矩阵不许空")
        for row in final["requirement_matrix"]:
            self.assertTrue(row.get("evidence"), f"每条需求都要有 evidence：{row}")

        for name in ("审核1-stage1-r1.md", "审核1-stage2-r1.md", "审核1-stage3-r1.md", "审核2-r1.md"):
            text = (proj / "reports" / name).read_text(encoding="utf-8")
            for section in SECTIONS:
                self.assertIn(section, text, f"{name} 缺五段式的 {section}")
            self.assertNotIn("（无：这是缺陷", text, f"{name} 的「依据」段不许为空")

        work = (proj / "reports" / "工作报告.md").read_text(encoding="utf-8")
        self.assertIn("## 审核", work)
        self.assertIn("## 偏差", work)
        self.assertIn("已完成", work.splitlines()[0])

        self.assertEqual(status_code, 0, status_err)
        data = H.json_out(status_out)
        self.assertEqual(data["final_verdict"], "通过")
        self.assertEqual(data["audit_runs"], 4)
        self.assertEqual(data["audit_threads"], 4, "3 轮逐步审核 + 1 轮终审 = 4 个 thread")
        self.assertEqual([row["status"] for row in data["stages"]], ["audited", "audited", "audited"])
        self.assertEqual([row["last_verdict"] for row in data["stages"]], ["通过"] * 3)
        self.assertTrue(data["audit_db_path"].endswith("checkpoints_audit.sqlite"))
        self.assertGreater(data["audit_db_size"], 0)

    def test_audit_show_prints_brief_and_verdict(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        with H.env(**H.standard_env(tmp_path, script="audit_pass.toml")):
            code, _out, err = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "gwas",
            ])
            self.assertEqual(code, 0, err)
            show_code, show_out, show_err = H.run_cli([
                "audit", "show", "--project", "demo", "--stage", "stage1", "--round", "1",
            ])
            replay_code, replay_out, replay_err = H.run_cli([
                "audit", "replay", "--project", "demo", "--stage", "stage1", "--round", "1",
            ])

        self.assertEqual(show_code, 0, show_err)
        for needle in ("baseline_paths", "target_dir", "step_checklist", "project_type",
                       "brief_sha256", "thread_id", "结论：通过"):
            self.assertIn(needle, show_out)
        self.assertIn("::step:stage1::r1", show_out)
        self.assertEqual(replay_code, 0, replay_err)
        self.assertIn("只读", replay_out)


if __name__ == "__main__":
    unittest.main()

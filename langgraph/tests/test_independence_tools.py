"""C3 独立性-工具：读执行体报告与派活简报被拒并记 blocked_read；读 inputs/ 允许。"""

from __future__ import annotations

import unittest
from pathlib import Path

import _p1_harness as H

from bioinfo_team.audit import independence


class BlacklistUnitCase(unittest.TestCase):
    def test_prefix_rules(self) -> None:
        cases = {
            "reports/执行体_stage1.md": "blocked_read",
            "reports/stage1.md": "blocked_read",
            "reports/审核1-stage1-r1.md": "blocked_read",
            "supervisor/派活-stage1.md": "blocked_read",
            "workspace/shell/0123456789abcdef.log": "blocked_read",
            "workspace/audit_briefs/step_stage2_r1.json": "blocked_read",
            "secrets.toml": "secret_path",
            "../escape.tsv": "path_outside_project",
        }
        for path, rule in cases.items():
            with self.subTest(path=path):
                decision = independence.check_read(path)
                self.assertFalse(decision.allowed, f"{path} 应当被拒")
                self.assertEqual(decision.rule, rule)

    def test_allowed_paths(self) -> None:
        for path in ("inputs/ref-gwas.tsv", "deliverable/d1.tsv", "scripts/stage-one.sh",
                     "reports/工作报告.md"):
            with self.subTest(path=path):
                self.assertTrue(independence.check_read(path).allowed, f"{path} 应当允许读")

    def test_own_brief_is_allowed(self) -> None:
        own = "workspace/audit_briefs/step_stage1_r1.json"
        self.assertTrue(independence.check_read(own, own_brief=own).allowed)
        other = independence.check_read("workspace/audit_briefs/step_stage2_r1.json", own_brief=own)
        self.assertFalse(other.allowed)


class BlacklistInGraphCase(unittest.TestCase):
    def test_blocked_reads_recorded_in_audit_state(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        with H.env(**H.standard_env(tmp_path, script="audit_pass.toml")):
            code, _out, err = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "gwas",
            ])
            self.assertEqual(code, 0, err)
            thread = H.audit_thread(tmp_path / "state", "::step:stage1::r1")
            values = H.audit_values(tmp_path / "state", thread)

        blocked = list(values.get("blocked_reads") or [])
        self.assertTrue(any("reports/执行体_stage1.md" in item for item in blocked), blocked)
        self.assertTrue(any("supervisor/派活-stage1.md" in item for item in blocked), blocked)
        self.assertTrue(all("blocked_read" in item for item in blocked), blocked)

        evidence = " ".join(values.get("evidence") or [])
        self.assertIn("inputs/ref-gwas.tsv", evidence, "读 inputs/ 应当成功并留下证据")
        self.assertIn("fs.stat inputs/ref-gwas.tsv", evidence)

        report = (proj / "reports" / "审核1-stage1-r1.md").read_text(encoding="utf-8")
        self.assertIn("读被拒", report)
        self.assertIn("reports/执行体_stage1.md", report)


if __name__ == "__main__":
    unittest.main()

"""C7 终审 diff：删 1 个期望产物 / 加 1 个非法文件 / 清空 1 个文件 → 三类都能命中。"""

from __future__ import annotations

import unittest
from pathlib import Path

import _p1_harness as H


class FinalDiffCase(unittest.TestCase):
    def test_c7_missing_extra_empty(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)

        # 造三种硬伤：删掉期望产物、塞一个未声明文件、把一个交付文件清空
        (proj / "deliverable" / "d1.tsv").unlink()
        (proj / "deliverable" / "evil.bin").write_bytes(b"\x00\x01\x02")
        (proj / "deliverable" / "d2.tsv").write_text("", encoding="utf-8")

        with H.env(**H.standard_env(tmp_path, script="audit_pass.toml")):
            code, _out, err = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "gwas",
                "--reference", str(proj / "reference"),
            ])
            self.assertEqual(code, 0, f"偏差不该阻断（P2 不阻断）：{err}")
            state = H.state_of(tmp_path / "state")

        final = state["final_audit"]
        diff = final["deliverable_diff"]
        self.assertIn("deliverable/d1.tsv", diff["missing"], diff)
        self.assertIn("deliverable/evil.bin", diff["extra"], diff)
        self.assertIn("deliverable/d2.tsv", diff["empty"], diff)
        self.assertEqual(final["verdict"], "偏差", "清单有硬伤时不许判通过")
        self.assertEqual(final["numbers"], {})

        self.assertTrue(final["receipt_check"], "回执核对不该为空")
        self.assertTrue(all(final["receipt_check"].values()), final["receipt_check"])
        self.assertTrue(final["requirement_matrix"])
        for row in final["requirement_matrix"]:
            self.assertTrue(row.get("evidence"), f"每条需求都要有 evidence：{row}")
            self.assertTrue(Path(proj / row["evidence"]).exists(), f"evidence 路径要真实存在：{row}")

        report = (proj / "reports" / "审核2-r1.md").read_text(encoding="utf-8")
        self.assertIn("## 交付清单差异", report)
        self.assertIn("## 需求覆盖矩阵", report)
        self.assertIn("deliverable/d1.tsv", report)
        self.assertIn("deliverable/evil.bin", report)
        self.assertIn("0 字节", report)

        work = (proj / "reports" / "工作报告.md").read_text(encoding="utf-8")
        self.assertIn("## 偏差", work)
        self.assertIn("审核2-r1.md", work, "偏差条目要指到终审报告")

    def test_whitelist_files_are_not_extra(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        for name in ("run.log", "tmp.tmp", "README.md5"):
            (proj / "deliverable" / name).write_text("x\n", encoding="utf-8")

        with H.env(**H.standard_env(tmp_path, script="audit_pass.toml")):
            code, _out, err = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "gwas",
                "--reference", str(proj / "reference"),
            ])
            self.assertEqual(code, 0, err)
            state = H.state_of(tmp_path / "state")

        diff = state["final_audit"]["deliverable_diff"]
        self.assertEqual(diff["extra"], [], f"白名单文件不算多出：{diff}")
        self.assertEqual(state["final_audit"]["verdict"], "通过")


    def test_diff_findings_survive_findings_limit(self) -> None:
        """MF-3：25 条模型 findings 会按上限截断并上报，但 1 缺/1 多/1 空必须留下。"""
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        (proj / "deliverable" / "d1.tsv").unlink()
        (proj / "deliverable" / "evil.bin").write_bytes(b"\x00\x01")
        (proj / "deliverable" / "d2.tsv").write_text("", encoding="utf-8")

        with H.env(**H.standard_env(tmp_path, script="audit_many_findings.toml")):
            code, _out, err = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "gwas",
                "--reference", str(proj / "reference"),
            ])
            self.assertEqual(code, 0, err)
            thread = H.audit_thread(tmp_path / "state", "::final::r1")
            values = H.audit_values(tmp_path / "state", thread)
            state = H.state_of(tmp_path / "state")

        findings = list(values.get("findings") or [])
        dropped = int(values.get("findings_dropped") or 0)
        self.assertEqual(dropped, 5, f"25 条模型 findings、上限 20 → 丢 5 条（实际 {dropped}）")
        self.assertEqual(len(findings), 23, f"20 条模型 + 3 条 diff 硬伤 = 23（实际 {len(findings)}）")
        for expected in (
            "缺期望产物：deliverable/d1.tsv",
            "交付目录里多出未声明文件：deliverable/evil.bin",
            "文件 0 字节：deliverable/d2.tsv",
        ):
            self.assertIn(expected, findings, f"diff 硬伤被截掉了：{expected}")
        self.assertEqual(state["final_audit"]["verdict"], "偏差")

        report = (proj / "reports" / "审核2-r1.md").read_text(encoding="utf-8")
        self.assertIn("另有 5 条", report, "报告要写明被截断的条数")
        for expected in ("deliverable/d1.tsv", "deliverable/evil.bin", "0 字节"):
            self.assertIn(expected, report)


if __name__ == "__main__":
    unittest.main()

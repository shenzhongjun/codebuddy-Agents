"""B5 失败可见 + B9 fail-closed。

B5：注入 ToolError / 产物缺失 → blocked、blockers 非空、报告标题含"未完成"、退出码 1、全文无"已完成"。
B9：真 provider 缺 model/key → 2；mock 缺剧本格 → 2 且指明缺哪一格。
"""

from __future__ import annotations

import unittest
from pathlib import Path

import _p1_harness as H


class FailureVisibleCase(unittest.TestCase):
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

    def test_tool_error_blocks_and_writes_blocked_report(self) -> None:
        code, err, proj, state = self._run("blocked.toml")
        self.assertEqual(code, 1, f"阻断必须非零退出：{err}")
        self.assertEqual(state["stage_runtime"]["status"], "blocked")
        blocked = [item for item in state["blockers"] if not item.startswith("ambiguity:")]
        self.assertTrue(blocked, "blockers 不许为空")
        self.assertTrue(any("toolerror" in item.lower() for item in blocked), blocked)

        report = proj / "reports" / "工作报告-未完成.md"
        self.assertTrue(report.is_file(), "阻断时必须写 工作报告-未完成.md")
        text = report.read_text(encoding="utf-8")
        self.assertIn("未完成", text.splitlines()[0])
        self.assertNotIn("已完成", text, "阻断报告全文不许出现已完成")
        self.assertFalse((proj / "reports" / "工作报告.md").exists(), "阻断时不许写正常收工报告")

    def test_missing_artifact_rework_then_blocked(self) -> None:
        code, err, proj, state = self._run("missing_artifact.toml")
        self.assertEqual(code, 1, f"产物缺失两轮后必须阻断：{err}")
        self.assertEqual(state["stage_runtime"]["status"], "blocked")
        self.assertEqual(state["stage_runtime"]["round"], 2, "回炉上限是 2 轮")
        checks = state["handoff_checks"]
        self.assertEqual(len(checks), 2, "两轮都要留 handoff 记录")
        self.assertFalse(checks[0]["ok"])
        self.assertFalse(checks[1]["ok"])
        self.assertIn("reports/stage1.md", checks[1]["missing"])
        self.assertFalse((proj / "reports" / "stage1.md").exists())

        report = proj / "reports" / "工作报告-未完成.md"
        text = report.read_text(encoding="utf-8")
        self.assertIn("未完成", text.splitlines()[0])
        self.assertNotIn("已完成", text)

    def test_status_reports_blocked(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        with H.env(**H.standard_env(tmp_path, script="blocked.toml")):
            H.run_cli(["run", "--project", "demo", "--root", str(proj), "--type", "gwas"])
            code, out, err = H.run_cli(["status", "--project", "demo", "--json"])
        self.assertEqual(code, 0, err)
        data = H.json_out(out)
        self.assertTrue(data["blocked"])
        self.assertTrue(data["blockers"])
        self.assertEqual(data["stages"][0]["status"], "blocked")


class FailClosedCase(unittest.TestCase):
    def test_real_provider_without_model_key_exits_2(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        env = H.standard_env(tmp_path)
        env["BIOINFO_TEAM_PROVIDER"] = "openai_compat"
        env["BIOINFO_TEAM_API_KEY"] = "sk-TEST-ONLY"  # key 有，但 model/base_url 缺
        with H.env(**env):
            # 不给 BASE_URL / API_KEY，也没有 config/models.toml
            code, _out, err = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "gwas",
            ])
        self.assertEqual(code, 2, err)
        self.assertIn("缺必填项", err)
        self.assertNotIn(H.API_KEY_SENTINEL, err)

    def test_provider_missing_exits_2(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        env = H.standard_env(tmp_path)
        env["BIOINFO_TEAM_PROVIDER"] = None
        with H.env(**env):
            code, _out, err = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "gwas",
            ])
        self.assertEqual(code, 2, err)
        self.assertIn("provider", err)

    def test_mock_without_script_exits_2(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        env = H.standard_env(tmp_path)
        env["BIOINFO_TEAM_MOCK_SCRIPT"] = None
        with H.env(**env):
            code, _out, err = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "gwas",
            ])
        self.assertEqual(code, 2, err)
        self.assertIn("剧本", err)

    def test_mock_script_gap_exits_2_and_names_the_cell(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        with H.env(**H.standard_env(tmp_path, script="gap.toml")):
            code, _out, err = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "support",
            ])
        self.assertEqual(code, 2, err)
        self.assertIn("缺格", err)
        self.assertIn("plan_stages", err)

    def test_mock_without_fake_now_exits_2(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        env = H.standard_env(tmp_path)
        env["BIOINFO_TEAM_FAKE_NOW"] = None
        with H.env(**env):
            code, _out, err = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "gwas",
            ])
        self.assertEqual(code, 2, err)
        self.assertIn("FAKE_NOW", err)

    def test_run_refuses_unfinished_thread(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        with H.env(**H.standard_env(tmp_path, script="blocked.toml")):
            first, _out, _err = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "gwas",
            ])
            self.assertEqual(first, 1)
            # blocked 的 thread 已经有完整存档（无 pending），再 run 应提示 --new-run
            second, _out2, err2 = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "gwas",
            ])
            self.assertEqual(second, 2, err2)
            self.assertIn("new-run", err2)


if __name__ == "__main__":
    unittest.main()

"""B2 续跑：`CRASH_AFTER=executor:stage2` 崩一次后 resume 能跑完，且已完成阶段不重跑。"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import unittest
from pathlib import Path

import _p1_harness as H


def _md5(path: Path) -> str:
    return hashlib.md5(path.read_bytes()).hexdigest()


class ResumeCase(unittest.TestCase):
    def test_crash_then_resume(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        env = H.standard_env(tmp_path)
        env["BIOINFO_TEAM_CRASH_AFTER"] = "executor:stage2"
        env["PYTHONPATH"] = str(H.DRAFT_ROOT / "src")

        crashed = subprocess.run(
            [sys.executable, "-m", "bioinfo_team.runtime.cli", "run",
             "--project", "demo", "--root", str(proj), "--type", "gwas"],
            cwd=str(H.DRAFT_ROOT),
            env={**os.environ, **env},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(crashed.returncode, 9, f"崩溃注入没生效：{crashed.stdout}\n{crashed.stderr}")
        self.assertIn("crash-inject", crashed.stderr)

        stage1_before = _md5(proj / "reports" / "stage1.md")
        self.assertFalse((proj / "reports" / "工作报告.md").exists(), "崩溃时不该有收工报告")

        env.pop("BIOINFO_TEAM_CRASH_AFTER")
        with H.env(**env):
            code, out, err = H.run_cli(["resume", "--project", "demo"])
            self.assertEqual(code, 0, f"续跑失败：{err}\n{out}")
            state = H.state_of(tmp_path / "state")

        self.assertTrue((proj / "reports" / "工作报告.md").is_file())
        self.assertEqual(_md5(proj / "reports" / "stage1.md"), stage1_before, "stage1 报告被重写了")
        self.assertEqual(state["run"]["mode"], "fresh", "run.mode 记录的是首次启动模式")

        paths = [item["path"] for item in state["artifacts"]]
        self.assertEqual(len(paths), len(set(paths)), f"artifacts 有重复：{paths}")
        self.assertEqual(len(state["handoff_checks"]), 3)
        self.assertTrue(all(check["ok"] for check in state["handoff_checks"]))

        with H.env(**env):
            code, out, err = H.run_cli(["status", "--project", "demo", "--json"])
        data = H.json_out(out)
        self.assertEqual(data["cursor"], 3)
        self.assertEqual([row["status"] for row in data["stages"]], ["audited", "audited", "audited"])

    def test_resume_without_archive_exits_2(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        with H.env(**H.standard_env(tmp_path)):
            code, _out, err = H.run_cli(["resume", "--project", "nope"])
        self.assertEqual(code, 2, err)
        self.assertIn("找不到", err)

    def test_resume_finished_thread_is_noop_success(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        with H.env(**H.standard_env(tmp_path)):
            first, _out, err = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "gwas",
            ])
            self.assertEqual(first, 0, err)
            again, out, err = H.run_cli(["resume", "--project", "demo"])
        self.assertEqual(again, 0, err)
        self.assertIn("已经跑完", err + out)


if __name__ == "__main__":
    unittest.main()

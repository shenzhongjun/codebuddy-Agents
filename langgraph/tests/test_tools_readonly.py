"""B4 只读边界：命令白名单、写路径 jail、拒绝理由入 shell_log。"""

from __future__ import annotations

import unittest
from pathlib import Path
from types import SimpleNamespace

import _p1_harness as H


def _ctx(proj: Path) -> SimpleNamespace:
    return SimpleNamespace(project_root=proj, force=False, current_stage="stage1")


class CommandPolicyCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = H.tmpdir()
        self.proj = H.copy_project(Path(self._tmp.name))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_reject_destructive_and_redirection(self) -> None:
        from bioinfo_team.policy import commands

        for cmd in (
            "rm -rf /",
            "ls > f",
            "ls >> f",
            "cat inputs/notes.md | head",
            "ls; rm -rf inputs",
            "ls && rm -rf inputs",
            "echo $(whoami)",
            "cd ..",
            "cd .. && ls",
            "cat /etc/passwd",
            "find . -delete",
            "find . -exec rm {} ;",
            "sed -i s/a/b/ inputs/notes.md",
            "python -c 'print(1)'",
            "chmod 777 inputs/notes.md",
            "sudo ls",
        ):
            with self.subTest(cmd=cmd):
                decision = commands.check_shell(cmd, self.proj)
                self.assertFalse(decision.allowed, f"{cmd} 应当被拒绝")
                self.assertTrue(decision.reason)

    def test_allow_readonly_commands(self) -> None:
        from bioinfo_team.policy import commands

        for cmd in (
            "pwd",
            "ls",
            "ls -1 inputs",
            "cat inputs/notes.md",
            "head -n 2 inputs/ref-gwas.tsv",
            "md5sum inputs/ref-gwas.tsv",
            "find inputs -name ref-gwas.tsv",
            "sed -n 1,2p inputs/ref-gwas.tsv",
            "cd inputs",
        ):
            with self.subTest(cmd=cmd):
                decision = commands.check_shell(cmd, self.proj)
                self.assertTrue(decision.allowed, f"{cmd} 应当允许，却被拒：{decision.reason}")


class WriteJailCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = H.tmpdir()
        self.proj = H.copy_project(Path(self._tmp.name))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_resolve_write_rejects_outside(self) -> None:
        from bioinfo_team.policy import paths

        for rel in ("/tmp/x.md", "../escape.md", "inputs/x.md", "scripts/x.md", "reports/../inputs/x.md"):
            with self.subTest(rel=rel):
                with self.assertRaises(paths.JailError):
                    paths.resolve_write(self.proj, rel)

    def test_resolve_write_allows_three_dirs(self) -> None:
        from bioinfo_team.policy import paths

        for rel in ("reports/stage1.md", "supervisor/需求表.md", "workspace/shell/0123456789abcdef.log"):
            with self.subTest(rel=rel):
                target = paths.resolve_write(self.proj, rel)
                self.assertTrue(str(target).startswith(str(self.proj.resolve())))

    def test_report_tool_ignores_model_supplied_path(self) -> None:
        from bioinfo_team.tools import registry

        ctx = _ctx(self.proj)
        result = registry.execute(
            "reports.write", {"content": "x", "path": "/tmp/evil.md"}, ctx, "executor"
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.rule, "unknown_arg")
        self.assertFalse(Path("/tmp/evil.md").exists())

    def test_report_tool_writes_framework_path(self) -> None:
        from bioinfo_team.tools import registry

        ctx = _ctx(self.proj)
        result = registry.execute("reports.write", {"content": "# 假报告\n"}, ctx, "executor")
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.data["artifact"]["path"], "reports/stage1.md")
        self.assertEqual((self.proj / "reports" / "stage1.md").read_text(encoding="utf-8"), "# 假报告\n")

        again = registry.execute("reports.write", {"content": "# 假报告\n"}, ctx, "executor")
        self.assertTrue(again.ok)
        self.assertTrue(again.data["skipped"], "同内容应当跳过，不重复写")

        conflict = registry.execute("reports.write", {"content": "# 改过的\n"}, ctx, "executor")
        self.assertFalse(conflict.ok)
        self.assertEqual(conflict.rule, "report_conflict")

    def test_shell_denial_recorded_in_log(self) -> None:
        from bioinfo_team.tools import registry

        ctx = _ctx(self.proj)
        result = registry.execute("shell.run", {"cmd": "ls > f"}, ctx, "executor")
        self.assertFalse(result.ok)
        entry = result.data["shell_log"]
        self.assertEqual(entry["exit_code"], -1)
        self.assertEqual(entry["stdout_path"], None)
        self.assertTrue(entry["stdout_head"])
        self.assertIn("拒绝", entry["stdout_head"][0])

    def test_shell_allowed_runs_in_project_cwd(self) -> None:
        from bioinfo_team.tools import registry

        ctx = _ctx(self.proj)
        result = registry.execute("shell.run", {"cmd": "pwd"}, ctx, "executor")
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.data["shell_log"]["exit_code"], 0)
        self.assertEqual(result.data["shell_log"]["stdout_head"][0], str(self.proj.resolve()))

    def test_orchestrator_has_no_shell(self) -> None:
        from bioinfo_team.tools import registry

        ctx = _ctx(self.proj)
        result = registry.execute("shell.run", {"cmd": "pwd"}, ctx, "orchestrator")
        self.assertFalse(result.ok)
        self.assertEqual(result.rule, "tool_not_allowed")


if __name__ == "__main__":
    unittest.main()

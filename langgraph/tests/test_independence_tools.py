"""C3 独立性-工具：读执行体报告与派活简报被拒并记 blocked_read；读 inputs/ 允许。

P2 整改（MF-1/MF-2）后另外钉住三件事：
- 绕过形式（`./`、`..`、目录不带斜杠）都要被规范化后拒掉；
- `fs.read` 对目录给结构化拒绝（不抛未捕获异常）；
- 允许的文件 `fs.read` 要返回正文，且 digest 等于**整个文件**的 sha256。
"""

from __future__ import annotations

import hashlib
import unittest
from pathlib import Path

import _p1_harness as H

from bioinfo_team.audit import independence
from bioinfo_team.tools import registry as tools_registry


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

    def test_bypass_forms_are_rejected(self) -> None:
        """MF-1：`./`、`..`、目录本身、双斜杠都不能绕过去。"""
        for path in (
            "./reports/stage1.md",
            ".//reports/stage1.md",
            "reports",
            "reports/",
            "reports/../reports/stage1.md",
            "./supervisor/派活-stage1.md",
            "workspace/audit_briefs/../audit_briefs/x.json",
            "/etc/passwd",
            "~/notes.md",
            "C:/Windows/win.ini",
            "reports\\stage1.md",
            "",
        ):
            with self.subTest(path=path):
                decision = independence.check_read(path)
                self.assertFalse(decision.allowed, f"{path!r} 应当被拒（实际 rule={decision.rule}）")

    def test_normalize_returns_canonical_path(self) -> None:
        self.assertEqual(independence.normalize("./inputs/ref-gwas.tsv")[0], "inputs/ref-gwas.tsv")
        self.assertEqual(independence.normalize(".//inputs//ref-gwas.tsv")[0], "inputs/ref-gwas.tsv")

    def test_allowed_paths(self) -> None:
        for path in ("inputs/ref-gwas.tsv", "deliverable/d1.tsv", "scripts/stage-one.sh",
                     "reports/工作报告.md"):
            with self.subTest(path=path):
                decision = independence.check_read(path)
                self.assertTrue(decision.allowed, f"{path} 应当允许读（rule={decision.rule}）")

    def test_own_brief_is_no_longer_exempt(self) -> None:
        """MF-1：`audit_briefs/` 一律拒，连自己那份也不例外。"""
        own = "workspace/audit_briefs/step_stage1_r1.json"
        decision = independence.check_read(own)
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.rule, "blocked_read")


class ReadToolCase(unittest.TestCase):
    """MF-2：`fs.read` 正文进得了上下文，digest 按整文件算。"""

    def _ctx(self, root: Path):
        class _Ctx:
            project_root = str(root)

        return _Ctx()

    def test_read_returns_content_and_full_file_digest(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        target = root / "inputs" / "notes.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        body = "样本数=500\n位点数=3\n" + ("填充行\n" * 2000)  # 故意超过 4KiB，触发 truncated
        target.write_text(body, encoding="utf-8")

        result = tools_registry.execute(
            "fs.read", {"path": "inputs/notes.md"}, self._ctx(root), "auditor_base"
        )
        self.assertTrue(result.ok, result.digest())
        self.assertIn("样本数=500", result.data["content"])
        self.assertTrue(result.data["truncated"])
        self.assertEqual(
            result.data["sha256"],
            hashlib.sha256(target.read_bytes()).hexdigest(),
            "digest 必须等于整个文件的 sha256，不是前 N 行",
        )
        self.assertEqual(result.data["size"], target.stat().st_size)
        self.assertLessEqual(len(result.data["head"]), 20)

    def test_read_directory_is_structured_refusal(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "inputs").mkdir()
        result = tools_registry.execute(
            "fs.read", {"path": "inputs"}, self._ctx(root), "auditor_base"
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.rule, "not_a_file")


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
        self.assertIn("fs.stat inputs/ref-gwas.tsv", evidence)
        self.assertIn("fs.read inputs/ref-gwas.tsv", evidence, "允许的文件要真的读到正文")

        report = (proj / "reports" / "审核1-stage1-r1.md").read_text(encoding="utf-8")
        self.assertIn("读被拒", report)
        self.assertIn("reports/执行体_stage1.md", report)

    def test_inspect_sees_allowed_file_body(self) -> None:
        """MF-2：正文真的进了上下文（用 spy 抓模型入参里的 tool 结果消息）。"""
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        with H.env(**H.standard_env(tmp_path, script="audit_pass.toml")):
            from bioinfo_team.graph.audit import nodes as audit_nodes
            from bioinfo_team.runtime import runner

            ctx = runner.RunContext.build(
                project_name="demo", project_type="gwas", project_root=proj,
                provider="mock", script_path=H.MOCK_DIR / "audit_pass.toml",
                state_dir=tmp_path / "state", repo_root=H.REPO_ROOT,
                manifest_path=None, mode="fresh", force=True, crash_after=None,
            )
            captured: list[str] = []
            original = audit_nodes.model_turn

            def spy(*args, **kwargs):
                for message in kwargs.get("extra_messages") or []:
                    if message.get("role") == "user":
                        captured.append(str(message.get("content")))
                return original(*args, **kwargs)

            state = {
                "project": {"name": "demo", "root": str(proj), "type": "gwas"},
                "plan": {"stages": [{
                    "stage_id": "stage1", "name": "质控",
                    "baseline_refs": ["inputs/ref-gwas.tsv"], "script_paths": [],
                    "expected_artifacts": ["reports/stage1.md"], "checklist": ["样本数复核"],
                }], "cursor": 0},
                "stage_runtime": {"stage_id": "stage1", "round": 1, "status": "done", "blockers": []},
                "executor_claims": {}, "blockers": [],
            }
            from unittest import mock

            with mock.patch.object(audit_nodes, "model_turn", spy):
                audit_nodes.audit_step_node(state, ctx)

        joined = "\n".join(captured)
        self.assertIn("正文（", joined, f"允许文件的正文没进上下文：{joined[:400]}")
        self.assertIn("整文件 sha256=", joined)
        self.assertIn("denied", joined, "被拒的读取要回灌成结构化拒绝")


if __name__ == "__main__":
    unittest.main()

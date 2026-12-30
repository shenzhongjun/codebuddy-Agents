"""P1.6：报告裁剪档契约 + 执行体参考文件上限 3→6。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from bioinfo_team.nodes import executor as executor_node
from bioinfo_team.prompts import assemble as assembler

REPO = Path(os.environ.get("BIOINFO_TEAM_REPO", "")).expanduser()


class BriefTest(unittest.TestCase):
    """裁剪档只保留清单声明的小节，体积必须远小于整份主管手册。"""

    def test_brief_is_small(self) -> None:
        brief = assembler.assemble_brief("report", "gwas", repo_root=REPO)
        full = assembler.assemble("supervisor", "gwas", repo_root=REPO)
        self.assertLess(len(brief.bundle_text), 20000, "裁剪档超过 2 万字符（约 5k tokens）")
        self.assertLess(len(brief.bundle_text), len(full.bundle_text) / 2)

    def test_brief_keeps_only_declared_sections(self) -> None:
        brief = assembler.assemble_brief("report", "gwas", repo_root=REPO)
        titles = {seg.title for seg in brief.segments}
        self.assertIn("5. 红线", titles)
        self.assertIn("6. 汇总与完整工作报告（落盘）", titles)
        self.assertNotIn("4. 派活简报模板（发给 bioinfo-executor）", titles)
        self.assertNotIn("3. 需求解析表（先填给用户看）", titles)

    def test_brief_unknown_name_fails(self) -> None:
        with self.assertRaises(assembler.AssemblyError):
            assembler.assemble_brief("nope", "gwas", repo_root=REPO)


class TokenBudgetTest(unittest.TestCase):
    """答复上限写进代码：默认 4000、需求/计划/审核 16000（m0-06 实测 8000 被推理吃光）、报告 8000。"""

    def test_defaults(self) -> None:
        from bioinfo_team.models import openai_compat
        from bioinfo_team.nodes import JSON_MAX_TOKENS, report

        self.assertEqual(openai_compat.DEFAULT_MAX_TOKENS, 4000)
        self.assertEqual(JSON_MAX_TOKENS, 16000)
        self.assertEqual(report.REPORT_MAX_TOKENS, 16000)

    def test_fallback_codes(self) -> None:
        from bioinfo_team.nodes import report

        self.assertEqual(report.summary_fallback_code("", "stop"), "model:empty_summary")
        self.assertEqual(report.summary_fallback_code("   ", ""), "model:empty_summary")
        self.assertEqual(report.summary_fallback_code("半句话", "length"), "model:length_truncated")
        self.assertEqual(report.summary_fallback_code("正常小结", "stop"), "")

    def test_framework_summary_uses_state_numbers(self) -> None:
        from bioinfo_team.nodes import report

        state = {
            "plan": {"stages": [{"stage_id": "stage1"}, {"stage_id": "stage2"}], "cursor": 2},
            "artifacts": [{"path": "reports/a.md"}, {"path": "reports/b.md"}],
            "shell_log": [{"exit_code": 0}, {"exit_code": 1}],
            "blockers": ["ambiguity:口径"],
        }
        text = report._framework_summary(state)
        self.assertIn("共 2 段", text)
        self.assertIn("2 份", text)
        self.assertIn("非零退出 1 条", text)
        self.assertIn("待用户确认：1 条", text)
        self.assertIn("模型本次未返回可用正文", text)


class FixedPlanRefsTest(unittest.TestCase):
    """固定执行体最多取 6 个参考文件（P1.6 从 3 提到 6）。"""

    def test_cap_is_six(self) -> None:
        self.assertEqual(executor_node.MAX_FIXED_REFS, 6)

    def test_fixed_plan_uses_six_refs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            (root / "inputs").mkdir(parents=True)
            refs = []
            for idx in range(7):
                rel = f"inputs/ref{idx}.tsv"
                (root / rel).write_text("a\tb\n1\t2\n", encoding="utf-8")
                refs.append(rel)
            state_dir = Path(tmp) / "state"
            ctx = _context(root, state_dir)
            state = {
                "project": {"name": "t", "type": "gwas", "root": str(root)},
                "plan": {
                    "stages": [{
                        "stage_id": "stage1", "name": "只读", "baseline_refs": refs,
                        "script_paths": [], "expected_artifacts": ["reports/stage1.md"],
                        "checklist": ["只读"],
                    }],
                    "cursor": 0,
                },
                "stage_runtime": {"stage_id": "stage1", "round": 1, "status": "running", "blockers": []},
                "executor_claims": {},
            }
            out = executor_node.executor(state, ctx)
            logs = out["shell_log"]
            wc = [item for item in logs if item["cmd"].startswith("wc -l")]
            head = [item for item in logs if item["cmd"].startswith("head")]
            self.assertEqual(len(wc), 6, "wc 只能跑前 6 个参考文件")
            self.assertEqual(len(head), 2, "head 只跑前 2 个参考文件")
            self.assertTrue(all(item["exit_code"] == 0 for item in logs))


def _context(root: Path, state_dir: Path):
    from bioinfo_team.runtime import runner

    script = Path(__file__).parent / "fixtures" / "mock" / "e2e.toml"
    os.environ.setdefault("BIOINFO_TEAM_FAKE_NOW", "2026-12-30T02:00:00")
    return runner.RunContext.build(
        project_name="t",
        project_type="gwas",
        project_root=root,
        provider="mock",
        script_path=script,
        state_dir=state_dir,
        repo_root=REPO,
        manifest_path=None,
        mode="fresh",
        force=True,
        crash_after=None,
        refs_path=None,
        executor_fixed=True,
    )


if __name__ == "__main__":
    unittest.main()

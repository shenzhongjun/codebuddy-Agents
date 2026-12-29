"""交付文档的最小一致性检查（F10 防回归）。

审查报告 F10 指出 `policy/README.md` 末尾有未闭合的代码围栏；复核（`grep -n '```'`）未复现，
但"围栏成对"是廉价且值得守的格式约束，落成测试避免以后引入。
P1 起把 `docs/p1-acceptance.md` 一并纳入。
"""

from __future__ import annotations

import unittest
from pathlib import Path

DRAFT_ROOT = Path(__file__).resolve().parent.parent

DOCS = [
    DRAFT_ROOT / "README.md",
    DRAFT_ROOT / "src/bioinfo_team/policy/README.md",
    DRAFT_ROOT / "docs/p0-acceptance.md",
    DRAFT_ROOT / "docs/p1-acceptance.md",
    DRAFT_ROOT / "docs/p2-acceptance.md",
]


class DocsLintCase(unittest.TestCase):
    def test_docs_exist(self) -> None:
        for path in DOCS:
            with self.subTest(doc=path.name):
                self.assertTrue(path.is_file(), f"缺文档：{path}")

    def test_code_fences_are_balanced(self) -> None:
        for path in DOCS:
            with self.subTest(doc=path.name):
                fences = [line for line in path.read_text(encoding="utf-8").splitlines()
                          if line.lstrip().startswith("```")]
                self.assertEqual(len(fences) % 2, 0, f"{path.name} 代码围栏数为奇数：{len(fences)}")

    def test_no_forbidden_sandbox_paths_in_docs(self) -> None:
        """F11：交付文档里不再出现沙箱工作区绝对路径（迁入仓库后会全部失效）。"""
        needles = ("/workspace/codebuddy-Agents-", "trae/agent-")
        for path in DOCS:
            text = path.read_text(encoding="utf-8")
            for needle in needles:
                with self.subTest(doc=path.name, needle=needle):
                    self.assertNotIn(needle, text)


if __name__ == "__main__":
    unittest.main()

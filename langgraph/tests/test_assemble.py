"""裁剪规则回归（P0-04 / 验收 A3、A5）。

断言口径：只按小节标题白名单裁剪，未声明的小节一律保留；
协议只进声明 protocol=true 的角色；缺文件/失效规则必须报错。
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from bioinfo_team.prompts import assemble

import _fake_repo

SKILL_A = "skills/role-a/SKILL.md"
AGENT_A = "agents/role-a.md"
PROTOCOL = "skills/protocol/SKILL.md"


class TrimCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.manifest = _fake_repo.build(self.root)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def render(self, ptype: str, role: str = "role-a") -> assemble.RenderedBundle:
        return assemble.assemble(role, ptype, repo_root=self.root, manifest_path=self.manifest)

    # ---- 进/不进 逐条 ---------------------------------------------------

    def test_gwas_keeps_gwas_sections_and_drops_methylation(self) -> None:
        bundle = self.render("gwas")
        self.assertIn("## 2. GWAS（仅 GWAS 项目读）", bundle.bundle_text)
        self.assertIn("### 5.2 GWAS 专用", bundle.bundle_text)
        self.assertNotIn("## 3. 甲基化（仅甲基化项目读）", bundle.bundle_text)
        self.assertNotIn("### 5.3 甲基化专用", bundle.bundle_text)
        self.assertNotIn("编号 S3", bundle.bundle_text)
        self.assertNotIn("编号 S53", bundle.bundle_text)

    def test_methylation_is_mirror_image(self) -> None:
        bundle = self.render("methylation")
        self.assertIn("## 3. 甲基化（仅甲基化项目读）", bundle.bundle_text)
        self.assertIn("### 5.3 甲基化专用", bundle.bundle_text)
        self.assertNotIn("## 2. GWAS（仅 GWAS 项目读）", bundle.bundle_text)
        self.assertNotIn("### 5.2 GWAS 专用", bundle.bundle_text)
        self.assertNotIn("编号 S2", bundle.bundle_text)

    def test_somatic_and_support_drop_both_branches(self) -> None:
        for ptype in ("somatic", "support"):
            with self.subTest(ptype=ptype):
                bundle = self.render(ptype)
                self.assertNotIn("仅 GWAS 项目读", bundle.bundle_text)
                self.assertNotIn("仅甲基化项目读", bundle.bundle_text)
                self.assertNotIn("### 5.2 GWAS 专用", bundle.bundle_text)
                self.assertNotIn("### 5.3 甲基化专用", bundle.bundle_text)
                # 通用小节必须还在（防"整份跳过"）
                self.assertIn("## 1. 通用步骤", bundle.bundle_text)
                self.assertIn("### 5.1 通用", bundle.bundle_text)

    def test_unlisted_sections_are_kept(self) -> None:
        bundle = self.render("gwas")
        for title in ("## 角色总则", "## 输出格式", "## 1. 通用步骤", "### 5.1 通用", "## 6. 代码块示例"):
            with self.subTest(title=title):
                self.assertIn(title, bundle.bundle_text)

    def test_protocol_only_for_declared_roles(self) -> None:
        with_protocol = self.render("gwas", role="role-a")
        self.assertIn(f"<!-- src: {PROTOCOL} §", with_protocol.bundle_text)

        without_protocol = self.render("support", role="role-b")
        self.assertNotIn(f"src: {PROTOCOL}", without_protocol.bundle_text)

    def test_protocol_is_not_trimmed(self) -> None:
        bundle = self.render("gwas")
        for title in ("## 0. 术语", "## 1. 独立性", "### 1.1 消息路由矩阵（硬性）"):
            with self.subTest(title=title):
                self.assertIn(title, bundle.bundle_text)

    def test_heading_inside_code_fence_is_not_a_section(self) -> None:
        bundle = self.render("gwas")
        self.assertNotIn("§这一行长得像标题但不该被切成小节", bundle.bundle_text)
        self.assertIn("这一行长得像标题但不该被切成小节", bundle.bundle_text)

    def test_section_order_is_agent_protocol_skill(self) -> None:
        bundle = self.render("gwas")
        order = [seg.src for seg in bundle.segments]
        firsts: list[str] = []
        for src in order:
            if not firsts or firsts[-1] != src:
                firsts.append(src)
        self.assertEqual(firsts, [AGENT_A, PROTOCOL, SKILL_A])

    def test_preamble_is_labelled(self) -> None:
        bundle = self.render("gwas")
        self.assertIn(f"<!-- src: {AGENT_A} §_preamble -->", bundle.bundle_text)

    def test_trim_record_matches_manifest(self) -> None:
        bundle = self.render("gwas")
        trimmed = {(trim["source"], trim["heading"]) for trim in bundle.trims}
        self.assertEqual(
            trimmed,
            {
                (SKILL_A, "3. 甲基化（仅甲基化项目读）"),
                (SKILL_A, "5.3 甲基化专用"),
            },
        )

    def test_parent_trim_records_child_titles(self) -> None:
        """F3：父小节整棵裁掉时，trims 里要带上被带走的子标题。"""
        bundle = self.render("support", role="role-b")
        self.assertNotIn("## 9. 成组小节", bundle.bundle_text)
        self.assertNotIn("9.1 子一", bundle.bundle_text)
        self.assertNotIn("9.2 子二", bundle.bundle_text)
        self.assertIn("## 核对", bundle.bundle_text)
        trims = [t for t in bundle.trims if t["source"] == "skills/role-b/SKILL.md"]
        self.assertEqual(len(trims), 1)
        self.assertEqual(trims[0]["heading"], "9. 成组小节")
        self.assertEqual(trims[0]["removed_titles"], ["9.1 子一", "9.2 子二"])

    def test_leaf_trim_has_empty_removed_titles(self) -> None:
        bundle = self.render("gwas")
        for trim in bundle.trims:
            with self.subTest(heading=trim["heading"]):
                self.assertEqual(trim["removed_titles"], [])

    # ---- 失败可见（A5） --------------------------------------------------

    def test_missing_source_file_fails_loudly(self) -> None:
        (self.root / AGENT_A).unlink()
        with self.assertRaises(assemble.AssemblyError) as ctx:
            self.render("gwas")
        self.assertIn(AGENT_A, str(ctx.exception))

    def test_missing_trim_target_fails_loudly(self) -> None:
        skill = self.root / SKILL_A
        skill.write_text(
            skill.read_text(encoding="utf-8").replace("### 5.3 甲基化专用", "### 5.3 改为别的标题"),
            encoding="utf-8",
        )
        with self.assertRaises(assemble.AssemblyError) as ctx:
            self.render("gwas")
        message = str(ctx.exception)
        self.assertIn("5.3 甲基化专用", message)
        self.assertIn(SKILL_A, message)

    def test_unsupported_project_type_is_refused_with_reason(self) -> None:
        with self.assertRaises(assemble.AssemblyError) as ctx:
            self.render("gwas", role="role-b")
        self.assertIn("只做 support", str(ctx.exception))

    def test_unknown_role_and_type(self) -> None:
        with self.assertRaises(assemble.AssemblyError):
            self.render("gwas", role="role-z")
        with self.assertRaises(assemble.AssemblyError):
            self.render("metagenome")

    def test_source_outside_repo_root_is_refused(self) -> None:
        outside = self.root.parent / "outside-skill.md"
        outside.write_text("# 外部\n", encoding="utf-8")
        try:
            with self.assertRaises(assemble.AssemblyError):
                assemble._resolve_source(self.root, "../outside-skill.md")
        finally:
            outside.unlink()


if __name__ == "__main__":
    unittest.main()

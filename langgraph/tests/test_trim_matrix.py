"""真实手册的裁剪矩阵回归（F4：把验收 A3 的"31/31 断言"落成可复算的测试）。

与 test_assemble.py 的区别：那份跑在假仓库上，验证"裁剪机制"；这份跑在真实 `agents/`、`skills/` 上，
验证"当前手册 + 当前 manifest 的 17 个组合是否符合验收表"。

启用方式（与 RealRepoManifestCase 同一开关）：

    BIOINFO_TEAM_REPO=~/.codebuddy PYTHONPATH=src python3 -m unittest discover -s tests -v

未设置该环境变量时整类跳过（沙箱/CI 无手册时不做假断言）。
"""

from __future__ import annotations

import os
import unittest
from pathlib import Path

from bioinfo_team.prompts import assemble

REPO = Path(os.environ["BIOINFO_TEAM_REPO"]) if os.environ.get("BIOINFO_TEAM_REPO") else None
PROTOCOL = "skills/bioinfo-team-protocol/SKILL.md"


def _bundle(cache: dict, role: str, ptype: str) -> assemble.RenderedBundle:
    key = (role, ptype)
    if key not in cache:
        cache[key] = assemble.assemble(role, ptype, repo_root=REPO)
    return cache[key]


@unittest.skipUnless(REPO, "设置 BIOINFO_TEAM_REPO 才跑真实手册的裁剪矩阵用例")
class TrimMatrixCase(unittest.TestCase):
    def setUp(self) -> None:
        self.manifest = assemble.load_manifest()
        self.cache: dict = {}

    def bundle(self, role: str, ptype: str) -> assemble.RenderedBundle:
        return _bundle(self.cache, role, ptype)

    # ---- 1) 协议注入矩阵：16 有 / 1 无 ----------------------------------

    def test_protocol_injection_matches_manifest_switch(self) -> None:
        for role, spec in self.manifest["roles"].items():
            for ptype in spec["types"]:
                with self.subTest(role=role, ptype=ptype):
                    has = any(seg.src == PROTOCOL for seg in self.bundle(role, ptype).segments)
                    self.assertEqual(has, spec["protocol"])

    # ---- 2) 两处直接断言（不在矩阵里的组合行为） -------------------------

    def test_all_four_roles_render_the_four_types(self) -> None:
        expected = 4 * 4  # 4 角色 × 4 类型
        pairs = [
            (role, ptype)
            for role, spec in self.manifest["roles"].items()
            for ptype in spec["types"]
        ]
        self.assertEqual(len(pairs), expected)
        for role, ptype in pairs:
            with self.subTest(role=role, ptype=ptype):
                self.assertTrue(self.bundle(role, ptype).segments)

    def test_manifest_covers_exactly_four_roles(self) -> None:
        """范围守卫：sysops 已移出移植范围，清单里不得再出现（防止回退式扩散）。"""
        self.assertEqual(
            set(self.manifest["roles"]),
            {"supervisor", "executor", "audit-step", "audit-final"},
        )
        self.assertNotIn("sysops", self.manifest["roles"])

    # ---- 3) executor：类型专属小节不串场 --------------------------------

    def test_executor_gwas_keeps_gwas_only(self) -> None:
        text = self.bundle("executor", "gwas").bundle_text
        self.assertIn("2. GWAS（仅 GWAS 项目读）", text)
        self.assertNotIn("3. 甲基化（仅甲基化项目读）", text)
        self.assertIn("5.2 GWAS 专用", text)
        self.assertNotIn("5.3 甲基化专用", text)

    def test_executor_methylation_keeps_methylation_only(self) -> None:
        text = self.bundle("executor", "methylation").bundle_text
        self.assertIn("3. 甲基化（仅甲基化项目读）", text)
        self.assertNotIn("2. GWAS（仅 GWAS 项目读）", text)
        self.assertIn("5.3 甲基化专用", text)
        self.assertNotIn("5.2 GWAS 专用", text)

    def test_executor_somatic_drops_both_branches(self) -> None:
        text = self.bundle("executor", "somatic").bundle_text
        self.assertNotIn("仅 GWAS 项目读", text)
        self.assertNotIn("仅甲基化项目读", text)

    def test_executor_support_keeps_shared_sections(self) -> None:
        text = self.bundle("executor", "support").bundle_text
        self.assertIn("5.1 通用", text)
        self.assertIn("1. 动手前必做", text)

    # ---- 4) supervisor ---------------------------------------------------

    def test_supervisor_gwas_drops_methylation_section(self) -> None:
        self.assertNotIn("8.2 甲基化项目检查单与监控", self.bundle("supervisor", "gwas").bundle_text)

    def test_supervisor_methylation_drops_gwas_section(self) -> None:
        self.assertNotIn("8.1 GWAS 项目", self.bundle("supervisor", "methylation").bundle_text)

    def test_supervisor_somatic_drops_whole_type_section(self) -> None:
        text = self.bundle("supervisor", "somatic").bundle_text
        self.assertNotIn("8. 项目类型专属（按需读）", text)
        self.assertNotIn("8.1 GWAS 项目", text)
        self.assertNotIn("8.2 甲基化项目检查单与监控", text)

    # ---- 5) audit-step ---------------------------------------------------

    def test_audit_step_gwas_drops_methylation_baseline(self) -> None:
        self.assertNotIn("甲基化审核基线", self.bundle("audit-step", "gwas").bundle_text)

    def test_audit_step_methylation_drops_gwas_examples(self) -> None:
        self.assertNotIn("各阶段独立复算样例（GWAS）", self.bundle("audit-step", "methylation").bundle_text)

    # ---- 6) audit-final --------------------------------------------------

    def test_audit_final_gwas_drops_methylation_section(self) -> None:
        self.assertNotIn("4.5 甲基化审核基线", self.bundle("audit-final", "gwas").bundle_text)

    def test_audit_final_methylation_keeps_methylation_section(self) -> None:
        self.assertIn("4.5 甲基化审核基线", self.bundle("audit-final", "methylation").bundle_text)

    def test_audit_final_mixed_section_is_kept_for_all_types(self) -> None:
        """§3 是跨类型混合小节（含通用"文件有效性"检查），按白名单不裁——有意为之。"""
        for ptype in ("gwas", "methylation", "somatic", "support"):
            with self.subTest(ptype=ptype):
                self.assertIn("内容正确性与结果合理性", self.bundle("audit-final", ptype).bundle_text)

    # ---- 7) 每个角色都保留自己的 agent 定义 ------------------------------

    def test_every_bundle_starts_with_its_agent_definition(self) -> None:
        for role, spec in self.manifest["roles"].items():
            for ptype in spec["types"]:
                with self.subTest(role=role, ptype=ptype):
                    bundle = self.bundle(role, ptype)
                    self.assertEqual(bundle.segments[0].src, spec["agent"])

    # ---- 8) 子树裁剪的 removed_titles 真实生效（F3） ----------------------

    def test_supervisor_somatic_trim_records_children(self) -> None:
        trims = [t for t in self.bundle("supervisor", "somatic").trims if t["heading"] == "8. 项目类型专属（按需读）"]
        self.assertEqual(len(trims), 1)
        self.assertEqual(trims[0]["removed_titles"], ["8.1 GWAS 项目", "8.2 甲基化项目检查单与监控"])


if __name__ == "__main__":
    unittest.main()

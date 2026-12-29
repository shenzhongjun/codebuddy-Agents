"""bundle 哈希稳定性与敏感性（P0-05 / 验收 A4、A5）。

- 同输入两次 → 同哈希、同正文；
- 改一个字 → 哈希必变，且 diff 指到"哪个文件哪一节"；
- 哈希不吃时间戳/主机名；provenance 不含手册正文；
- 落盘幂等，篡改后拒绝覆盖（防"哈希相同内容不同"）。
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from bioinfo_team.prompts import assemble

import _fake_repo

SKILL_A = "skills/role-a/SKILL.md"


class HashCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "repo"
        self.state = Path(self._tmp.name) / "state"
        self.manifest = _fake_repo.build(self.root)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def render(self, ptype: str = "gwas") -> assemble.RenderedBundle:
        return assemble.assemble("role-a", ptype, repo_root=self.root, manifest_path=self.manifest)

    def test_same_input_same_hash_twice(self) -> None:
        first = self.render()
        second = self.render()
        self.assertEqual(first.hash, second.hash)
        self.assertEqual(first.bundle_text, second.bundle_text)
        self.assertEqual(first.bundle_sha256, second.bundle_sha256)

    def test_hash_is_stable_across_machines_and_time(self) -> None:
        """哈希只由源字节+清单+角色+类型决定：手工重算与实现一致。"""
        from bioinfo_team.prompts import hashing

        bundle = self.render()
        sources = [(rel, data) for rel, data in bundle.sources]
        recomputed = hashing.bundle_hash(
            "role-a", "gwas", self.manifest.read_bytes(), list(reversed(sources))
        )
        self.assertEqual(bundle.hash, recomputed, "源文件顺序不应影响哈希")

    def test_type_changes_hash(self) -> None:
        self.assertNotEqual(self.render("gwas").hash, self.render("methylation").hash)

    def test_one_byte_change_changes_hash_and_diff_points_to_section(self) -> None:
        before = self.render()
        skill = self.root / SKILL_A
        text = skill.read_text(encoding="utf-8")
        skill.write_text(text.replace("编号 S1", "编号 S1改", 1), encoding="utf-8")
        after = self.render()

        self.assertNotEqual(before.hash, after.hash)
        changes = assemble.diff_bundles(before.segments, after.segments)
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0]["change"], "正文变化")
        self.assertEqual(changes[0]["source"], SKILL_A)
        self.assertEqual(changes[0]["section"], "1. 通用步骤")

    def test_manifest_change_changes_hash(self) -> None:
        before = self.render()
        manifest_text = self.manifest.read_text(encoding="utf-8")
        self.manifest.write_text(manifest_text + "\n# 只加一行注释\n", encoding="utf-8")
        after = self.render()
        self.assertNotEqual(before.hash, after.hash)
        self.assertEqual(before.bundle_text, after.bundle_text, "正文没变，只有规则版本变")

    def test_trim_change_is_visible_as_added_section(self) -> None:
        before = self.render("gwas")
        manifest_text = self.manifest.read_text(encoding="utf-8")
        self.manifest.write_text(
            manifest_text.replace('exclude = ["3. 甲基化（仅甲基化项目读）", "5.3 甲基化专用"]', "exclude = []", 1),
            encoding="utf-8",
        )
        after = self.render("gwas")
        changes = assemble.diff_bundles(before.segments, after.segments)
        added = {c["section"] for c in changes if c["change"] == "新增小节"}
        self.assertIn("3. 甲基化（仅甲基化项目读）", added)
        self.assertIn("5.3 甲基化专用", added)

    def test_provenance_has_no_manual_text(self) -> None:
        bundle = self.render()
        provenance = assemble.build_provenance(bundle)
        blob = json.dumps(provenance, ensure_ascii=False)
        self.assertNotIn("编号 S1", blob)
        self.assertNotIn("假正文", blob)
        self.assertEqual(provenance["role"], "role-a")
        self.assertEqual(provenance["project_type"], "gwas")
        self.assertEqual(provenance["bundle_hash"], bundle.hash)
        self.assertEqual(len(provenance["sources"]), 3)
        self.assertEqual(
            [(t["source"], t["heading"]) for t in provenance["trims"]],
            [(SKILL_A, "3. 甲基化（仅甲基化项目读）"), (SKILL_A, "5.3 甲基化专用")],
        )
        self.assertIn("generated_at", provenance, "时间只进 provenance，不进哈希")

    def test_write_bundle_is_idempotent(self) -> None:
        bundle = self.render()
        target, existed = assemble.write_bundle(bundle, self.state)
        self.assertFalse(existed)
        self.assertEqual(target, self.state / "prompts" / bundle.hash)
        for name in ("bundle.md", "provenance.json", "sources.txt"):
            self.assertTrue((target / name).is_file(), f"缺 {name}")
        self.assertEqual((target / "bundle.md").read_text(encoding="utf-8"), bundle.bundle_text)

        again, existed_again = assemble.write_bundle(self.render(), self.state)
        self.assertTrue(existed_again)
        self.assertEqual(again, target)

    def test_tampered_bundle_is_not_overwritten(self) -> None:
        bundle = self.render()
        target, _ = assemble.write_bundle(bundle, self.state)
        (target / "bundle.md").write_text("被篡改\n", encoding="utf-8")
        with self.assertRaises(assemble.AssemblyError):
            assemble.write_bundle(self.render(), self.state)

    def test_roundtrip_load_bundle_matches_render(self) -> None:
        bundle = self.render()
        target, _ = assemble.write_bundle(bundle, self.state)
        provenance, segments = assemble.load_bundle(target)
        self.assertEqual(provenance["bundle_hash"], bundle.hash)
        self.assertEqual(
            [(seg.src, seg.title, seg.text) for seg in segments],
            [(seg.src, seg.title, seg.text) for seg in bundle.segments],
        )
        self.assertEqual(assemble.diff_bundles(segments, bundle.segments), [])


if __name__ == "__main__":
    unittest.main()

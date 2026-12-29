"""装配清单完整性（P0-02/P0-04）：每个角色源文件存在、无漏配、非法清单会失败。"""

from __future__ import annotations

import argparse
import os
import tempfile
import unittest
from pathlib import Path

from bioinfo_team.prompts import assemble
from bioinfo_team.runtime import cli

import _fake_repo


class ManifestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.manifest_path = _fake_repo.build(self.root)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_manifest_loads_and_covers_roles(self) -> None:
        manifest = assemble.load_manifest(self.manifest_path)
        self.assertEqual(manifest["manifest_version"], 1)
        self.assertEqual(set(manifest["roles"]), {"role-a", "role-b"})
        self.assertIn("gwas", manifest["types"])

    def test_every_declared_source_exists(self) -> None:
        manifest = assemble.load_manifest(self.manifest_path)
        for role, spec in manifest["roles"].items():
            for rel in (spec["agent"], spec["skill"]):
                with self.subTest(role=role, file=rel):
                    self.assertTrue(assemble._resolve_source(self.root, rel).is_file())

    def test_missing_required_field_is_rejected(self) -> None:
        broken = self.manifest_path.read_text(encoding="utf-8").replace(
            'model_slot = "role-a"\n', "", 1
        )
        path = self.root / "broken-field.toml"
        path.write_text(broken, encoding="utf-8")
        with self.assertRaisesRegex(assemble.AssemblyError, "model_slot"):
            assemble.load_manifest(path)

    def test_trim_for_undeclared_type_is_rejected(self) -> None:
        broken = self.manifest_path.read_text(encoding="utf-8").replace(
            "[roles.role-b.trim.support]", "[roles.role-b.trim.gwas]"
        )
        path = self.root / "broken-trim.toml"
        path.write_text(broken, encoding="utf-8")
        with self.assertRaisesRegex(assemble.AssemblyError, "trim.gwas"):
            assemble.load_manifest(path)

    def test_roles_declare_protocol_switch_explicitly(self) -> None:
        manifest = assemble.load_manifest(self.manifest_path)
        self.assertTrue(manifest["roles"]["role-a"]["protocol"])
        self.assertFalse(manifest["roles"]["role-b"]["protocol"])

    def test_missing_manifest_file(self) -> None:
        with self.assertRaisesRegex(assemble.AssemblyError, "装配清单不存在"):
            assemble.load_manifest(self.root / "nope.toml")


class DoctorCase(unittest.TestCase):
    """doctor 的检查项必须覆盖装配器的全部输入（F2），且不能把"未接线配置"说成生效（F1）。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "repo"
        self.manifest = _fake_repo.build(self.root)
        self.state = Path(self._tmp.name) / "state"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def args(self) -> argparse.Namespace:
        return argparse.Namespace(
            command="doctor",
            repo=str(self.root),
            state_dir=str(self.state),
            manifest=str(self.manifest),
            settings=None,
        )

    @staticmethod
    def find(checks, name: str):
        for status, item_name, evidence in checks:
            if item_name == name:
                return status, evidence
        raise AssertionError(f"doctor 缺少检查项：{name}")

    def test_sources_check_passes_with_protocol_present(self) -> None:
        status, evidence = self.find(cli.collect_checks(self.args(), {}), "清单内源文件全部存在")
        self.assertEqual(status, "PASS")
        self.assertIn("含协作协议", evidence)

    def test_missing_protocol_file_makes_doctor_fail(self) -> None:
        (self.root / "skills/protocol/SKILL.md").unlink()
        status, evidence = self.find(cli.collect_checks(self.args(), {}), "清单内源文件全部存在")
        self.assertEqual(status, "FAIL")
        self.assertIn("skills/protocol/SKILL.md", evidence)

    def test_unwired_settings_keys_are_reported_as_warn(self) -> None:
        settings = {
            "paths": {"repo_root": "~/.codebuddy", "state_dir": "~/work/team-state"},
            "policy": {"mode": "conservative"},
            "logging": {"level": "INFO"},
        }
        status, evidence = self.find(cli.collect_checks(self.args(), settings), "配置键已接线")
        self.assertEqual(status, "WARN")
        self.assertIn("policy.mode", evidence)
        self.assertIn("logging.level", evidence)

    def test_all_wired_settings_keys_pass(self) -> None:
        settings = {"paths": {"repo_root": "~/.codebuddy", "state_dir": "~/work/team-state"}}
        status, _ = self.find(cli.collect_checks(self.args(), settings), "配置键已接线")
        self.assertEqual(status, "PASS")


@unittest.skipUnless(os.environ.get("BIOINFO_TEAM_REPO"), "设置 BIOINFO_TEAM_REPO 才跑真实仓库集成用例")
class RealRepoManifestCase(unittest.TestCase):
    """对真实仓库只读核对：5 个角色源文件齐全、清单内源文件全部可读。"""

    def test_five_roles_and_sources(self) -> None:
        repo = Path(os.environ["BIOINFO_TEAM_REPO"])
        manifest = assemble.load_manifest()
        self.assertEqual(
            set(manifest["roles"]),
            {"supervisor", "executor", "audit-step", "audit-final"},
            "移植范围是 4 角色（sysops 已于 2026-12-29 移出）",
        )
        for role, spec in manifest["roles"].items():
            for rel in (spec["agent"], spec["skill"]):
                with self.subTest(role=role, file=rel):
                    self.assertTrue((repo / rel).is_file(), f"缺 {rel}")
        self.assertIn("skills/bioinfo-team-protocol/SKILL.md", manifest["protocol_file"])


if __name__ == "__main__":
    unittest.main()

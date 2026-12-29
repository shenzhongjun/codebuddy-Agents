"""B3 状态契约：必填键、16KiB 上限、无 key/全文、audit_brief 恰四键、v1 存档被拒。"""

from __future__ import annotations

import inspect
import json
import sqlite3
import unittest
from pathlib import Path

import _p1_harness as H

REQUIRED_KEYS = {
    "project",
    "run",
    "provenance",
    "requirement",
    "plan",
    "stage_runtime",
    "executor_claims",
    "handoff_checks",
    "artifacts",
    "model_calls",
    "report_paths",
    "shell_log",
    "blockers",
}


class StateContractCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = H.tmpdir()
        cls.tmp_path = Path(cls._tmp.name)
        cls.proj = H.copy_project(cls.tmp_path)
        with H.env(**H.standard_env(cls.tmp_path)):
            cls.code, _out, cls.err = H.run_cli([
                "run", "--project", "demo", "--root", str(cls.proj), "--type", "gwas",
            ])
        cls.state = H.state_of(cls.tmp_path / "state")

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def test_run_succeeded(self) -> None:
        self.assertEqual(self.code, 0, self.err)

    def test_required_keys_present(self) -> None:
        missing = REQUIRED_KEYS - set(self.state)
        self.assertFalse(missing, f"缺字段：{missing}")

    def test_state_version_is_3(self) -> None:
        from bioinfo_team.runtime.state import MIN_SUPPORTED_VERSION, STATE_VERSION

        self.assertEqual(STATE_VERSION, 3)
        self.assertEqual(MIN_SUPPORTED_VERSION, 2, "v2 存档允许读（缺字段补默认）")

    def test_field_size_under_limit(self) -> None:
        from bioinfo_team.runtime.state import MAX_FIELD_BYTES, canonical_json, check_state

        check_state(self.state)  # 触发断言：超限即抛
        for key, value in self.state.items():
            size = len(canonical_json(value).encode("utf-8"))
            self.assertLessEqual(size, MAX_FIELD_BYTES, f"字段 {key} 过大")

    def test_no_secret_or_prompt_text(self) -> None:
        from bioinfo_team.prompts import assemble as assembler

        serialized = json.dumps(self.state, ensure_ascii=False, default=str)
        self.assertNotIn(H.API_KEY_SENTINEL, serialized, "state 里出现了 api key")
        self.assertNotIn("api_key", serialized)

        bundle = assembler.assemble(
            "supervisor", "gwas", repo_root=H.REPO_ROOT,
        )
        probe = bundle.bundle_text[2000:2400]
        self.assertTrue(probe.strip(), "bundle 太短，探测片段无效")
        self.assertNotIn(probe, serialized, "state 里出现了 system prompt 正文")

    def test_model_calls_store_hashes_only(self) -> None:
        calls = self.state["model_calls"]
        self.assertTrue(calls)
        for call in calls:
            self.assertEqual(set(call), {"node", "slot", "provider", "prompt_hash", "response_sha256", "turn"})
            self.assertEqual(len(call["prompt_hash"]), 64)
            self.assertEqual(len(call["response_sha256"]), 64)

    def test_executor_claims_not_empty(self) -> None:
        claims = self.state["executor_claims"]
        self.assertEqual(set(claims), {"stage1", "stage2", "stage3"})
        for claim in claims.values():
            self.assertTrue(claim["abs_paths"], "claims.abs_paths 不许空")

    def test_audit_brief_keys_exactly_four(self) -> None:
        from bioinfo_team.runtime import projection

        brief = projection.audit_brief(self.state)
        self.assertEqual(
            set(brief),
            {"baseline_paths", "target_dir", "step_checklist", "project_type"},
        )
        self.assertNotIn("claims", json.dumps(brief, ensure_ascii=False))
        source = inspect.getsource(projection.audit_brief)
        self.assertNotIn("executor_claims", source, "audit_brief 不许碰执行体自述")

    def test_v1_archive_rejected(self) -> None:
        from bioinfo_team.runtime import checkpointer
        from bioinfo_team.runtime.state import StateContractError

        with H.tmpdir() as tmp:
            state_dir = Path(tmp) / "legacy"
            state_dir.mkdir()
            db = state_dir / checkpointer.DB_NAME
            conn = sqlite3.connect(db)
            conn.execute(f"CREATE TABLE {checkpointer.META_TABLE} (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            conn.execute(
                f"INSERT INTO {checkpointer.META_TABLE}(key, value) VALUES ('state_version', '1')"
            )
            conn.commit()
            conn.close()

            with self.assertRaises(StateContractError) as ctx:
                checkpointer.open_store(state_dir)
            self.assertIn("不兼容", str(ctx.exception))
            self.assertTrue(db.is_file(), "v1 库不许被自动删除")

    def test_check_state_rejects_oversize_and_secrets(self) -> None:
        from bioinfo_team.runtime.state import MAX_FIELD_BYTES, StateContractError, check_state

        with self.assertRaises(StateContractError):
            check_state({"big": "x" * (MAX_FIELD_BYTES + 1)})
        with self.assertRaises(StateContractError):
            check_state({"api_key": "sk-xxx"})
        check_state({"artifacts": [{"path": "reports/a.md", "sha256": "0" * 64, "size": 1,
                                    "produced_by": "executor", "kind": "报告"}]})


if __name__ == "__main__":
    unittest.main()

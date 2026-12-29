"""C4 独立性-上下文：执行体自述标记不得出现在审核库、主库 state、简报快照三处。"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

import _p1_harness as H

MAGIC = "SELF_CLAIM_MAGIC"


class IndependenceContextCase(unittest.TestCase):
    def test_magic_never_leaks(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        with H.env(**H.standard_env(tmp_path, script="audit_magic.toml")):
            code, _out, err = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "gwas",
            ])
            self.assertEqual(code, 0, err)
            state = H.state_of(tmp_path / "state")
            audit_states = H.all_audit_states(tmp_path / "state")
            snapshots = H.brief_snapshots(proj)

        # 前提：标记确实写在执行体的报告文件里（否则这个用例没意义）
        self.assertIn(MAGIC, (proj / "reports" / "stage1.md").read_text(encoding="utf-8"))

        self.assertTrue(audit_states, "审核库该有 thread")
        for thread, values in audit_states.items():
            payload = json.dumps(values, ensure_ascii=False, default=str)
            self.assertNotIn(MAGIC, payload, f"审核库 {thread} 里泄漏了自述标记")

        self.assertNotIn(MAGIC, json.dumps(state, ensure_ascii=False, default=str),
                         "主库 state 里泄漏了自述标记")

        self.assertTrue(snapshots, "简报快照必须落盘")
        for rel, text in snapshots.items():
            self.assertNotIn(MAGIC, text, f"简报快照 {rel} 里泄漏了自述标记")

        # 审核员想读执行体报告被拒（锁 2 生效）
        thread = H.audit_thread(tmp_path / "state", "::step:stage1::r1")
        blocked = list(H.audit_values(tmp_path / "state", thread).get("blocked_reads") or [])
        self.assertTrue(any("reports/stage1.md" in item for item in blocked), blocked)


if __name__ == "__main__":
    unittest.main()

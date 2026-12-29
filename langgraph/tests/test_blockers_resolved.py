"""blocker resolved 语义：active 影响退出码，resolved 只进历史。"""

from __future__ import annotations

import unittest

from bioinfo_team.runtime import state as state_mod


class BlockerHistoryTest(unittest.TestCase):
    def test_active_blocker_blocks(self) -> None:
        state = {"blockers": ["model:empty_summary"]}
        self.assertTrue(state_mod.is_blocked(state))
        self.assertEqual(state_mod.active_blockers(state), ["model:empty_summary"])

    def test_resolved_blocker_does_not_block_and_keeps_history(self) -> None:
        state = {
            "blockers": ["model:empty_summary"],
            "blocker_history": [],
        }
        active, history = state_mod.resolve_model_blockers(state, "2026-12-30T03:20:00", "后续 write_report 成功覆盖")
        merged = {"blockers": active, "blocker_history": history}
        self.assertEqual(active, [])
        self.assertFalse(state_mod.is_blocked(merged), "resolved 后不该再阻断")
        self.assertEqual(len(history), 1)
        self.assertTrue(history[0]["resolved"])
        self.assertEqual(history[0]["code"], "model:empty_summary")
        self.assertEqual(history[0]["resolved_reason"], "后续 write_report 成功覆盖")
        self.assertEqual(len(state_mod.blocker_history(merged)), 1, "历史必须保留")

    def test_ambiguity_blocker_not_auto_resolved(self) -> None:
        state = {"blockers": ["ambiguity:分组定义"]}
        active, history = state_mod.resolve_model_blockers(state, "t", "r")
        self.assertEqual(active, ["ambiguity:分组定义"])
        self.assertEqual(history, [])

    def test_old_archive_without_history_key(self) -> None:
        state = {"blockers": []}
        self.assertEqual(state_mod.blocker_history(state), [])
        self.assertFalse(state_mod.is_blocked(state))
        self.assertFalse(state_mod.is_blocked({}), "旧存档连 blockers 都没有也不能崩")


if __name__ == "__main__":
    unittest.main()

"""B6 确定性：同剧本同 FAKE_NOW，两个 state_dir 各跑一次 → 报告字节、artifact 哈希、响应哈希序列全一致。"""

from __future__ import annotations

import unittest
from pathlib import Path

import _p1_harness as H

TEXT_SUFFIXES = (".md",)


def _texts(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and path.suffix in TEXT_SUFFIXES:
            out[str(path.relative_to(root)).replace("\\", "/")] = path.read_text(encoding="utf-8")
    return out


class DeterminismCase(unittest.TestCase):
    def test_two_runs_identical(self) -> None:
        with H.tmpdir() as tmp:
            base = Path(tmp)
            proj_a = H.copy_project(base, "a")
            proj_b = H.copy_project(base, "b")

            with H.env(**H.standard_env(base / "run-a")):
                code, _out, err = H.run_cli([
                    "run", "--project", "demo", "--root", str(proj_a), "--type", "gwas",
                ])
            self.assertEqual(code, 0, err)
            with H.env(**H.standard_env(base / "run-b")):
                code, _out, err = H.run_cli([
                    "run", "--project", "demo", "--root", str(proj_b), "--type", "gwas",
                ])
            self.assertEqual(code, 0, err)

            texts_a = _texts(proj_a)
            texts_b = _texts(proj_b)
            self.assertEqual(sorted(texts_a), sorted(texts_b))
            for rel in sorted(texts_a):
                self.assertEqual(texts_a[rel], texts_b[rel], f"{rel} 字节不一致")

            state_a = H.state_of(base / "run-a" / "state")
            state_b = H.state_of(base / "run-b" / "state")
            sha_a = sorted(item["sha256"] for item in state_a["artifacts"])
            sha_b = sorted(item["sha256"] for item in state_b["artifacts"])
            self.assertEqual(sha_a, sha_b, "artifact sha256 不一致")

            seq_a = [call["response_sha256"] for call in state_a["model_calls"]]
            seq_b = [call["response_sha256"] for call in state_b["model_calls"]]
            self.assertEqual(seq_a, seq_b, "响应哈希序列不一致")
            # 主图 13 次（需求 1 + 计划 1 + 执行体 10 + 报告 1）+ 审核汇总 4 条（3 轮逐步 + 1 轮终审）
            self.assertEqual(len(seq_a), 17, "P2 起 state.model_calls 应当是 17 条（审核子图只回汇总条）")
            # MF-6：恢复"同一次运行里响应不许撞车"的原断言（e2e 剧本已按阶段区分审核结论文本）
            self.assertEqual(len(set(seq_a)), len(seq_a), "同一次运行里响应不该重复到撞车")
            audit_calls = [call for call in state_a["model_calls"] if call["node"].startswith("audit:")]
            self.assertEqual(len(audit_calls), 4, "审核台账里要有 audit:<family> 的汇总调用记录")
            self.assertTrue(all(call["slot"] in ("audit-step", "audit-final") for call in audit_calls))
            # 审核结论在三个阶段上文本相同（都是"通过"），所以这里按 prompt_hash 查撞车
            keys = [(call["node"], call["prompt_hash"]) for call in state_a["model_calls"]]
            self.assertEqual(len(set(keys)), len(keys), "同一次运行里 (node, prompt_hash) 不该重复")

    def test_reports_have_no_clock_or_random(self) -> None:
        with H.tmpdir() as tmp:
            base = Path(tmp)
            proj = H.copy_project(base)
            with H.env(**H.standard_env(base)):
                H.run_cli(["run", "--project", "demo", "--root", str(proj), "--type", "gwas"])
            for rel, text in _texts(proj).items():
                with self.subTest(path=rel):
                    self.assertNotIn("2026-12-3", text, "报告里不该出现时间戳（只能来自 fake_now，且不落报告）")
                    for needle in ("random", "uuid"):
                        self.assertNotIn(needle, text.lower())


if __name__ == "__main__":
    unittest.main()

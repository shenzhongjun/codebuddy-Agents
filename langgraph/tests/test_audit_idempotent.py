"""C10 幂等：审核跑完、写回父图之前崩一次 → resume 复用审核结果，不重跑、不重复记账。"""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path

import _p1_harness as H

from bioinfo_team.runtime import runner as runner_mod


class AuditIdempotentCase(unittest.TestCase):
    def test_crash_after_audit_then_resume(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        env = H.standard_env(tmp_path, script="audit_pass.toml")
        env["BIOINFO_TEAM_CRASH_AFTER"] = "audit-post:stage1"
        env["PYTHONPATH"] = str(H.DRAFT_ROOT / "src")

        crashed = subprocess.run(
            [sys.executable, "-m", "bioinfo_team.runtime.cli", "run",
             "--project", "demo", "--root", str(proj), "--type", "gwas"],
            cwd=str(H.DRAFT_ROOT),
            env={**os.environ, **env},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(crashed.returncode, 9, f"崩溃注入没生效：{crashed.stdout}\n{crashed.stderr}")
        self.assertIn("crash-inject", crashed.stderr)

        # 崩溃时：审核库里已经有 stage1-r1 的完整结果，但主库还没记这笔账
        state_dir = tmp_path / "state"
        thread = H.audit_thread(state_dir, "::step:stage1::r1")
        self.assertEqual(H.audit_values(state_dir, thread).get("verdict"), "通过")
        before = H.state_of(state_dir)
        self.assertEqual(before.get("audit_runs") or [], [], "崩溃点必须在写回父图之前")

        env.pop("BIOINFO_TEAM_CRASH_AFTER")
        with H.env(**env):
            code, _out, err = H.run_cli(["resume", "--project", "demo"])
            self.assertEqual(code, 0, f"续跑必须能跑完：{err}")
            state = H.state_of(state_dir)
            threads = H.audit_threads(state_dir)

        runs = state["audit_runs"]
        keys = [(item["family"], item["stage_id"], item["round"]) for item in runs]
        self.assertEqual(len(keys), len(set(keys)), f"audit_runs 出现重复：{keys}")
        self.assertEqual(len(runs), 4, f"3 轮逐步审核 + 1 轮终审 = 4 条：{keys}")
        self.assertEqual(len(threads), 4, f"审核 thread 不该重复：{threads}")
        self.assertEqual(sorted(item["verdict"] for item in runs), ["通过"] * 4)
        self.assertTrue((proj / "reports" / "工作报告.md").is_file())

    def test_rerun_of_same_thread_reuses_audit(self) -> None:
        """同一个 (family, stage, round) 再进一次审核：直接复用，不产生第二条台账。"""
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        with H.env(**H.standard_env(tmp_path, script="audit_pass.toml")):
            from bioinfo_team.runtime import runner
            from bioinfo_team.graph.audit import nodes as audit_nodes

            ctx = runner.RunContext.build(
                project_name="demo", project_type="gwas", project_root=proj,
                provider="mock", script_path=H.MOCK_DIR / "audit_pass.toml",
                state_dir=tmp_path / "state", repo_root=H.REPO_ROOT,
                manifest_path=None, mode="fresh", force=True, crash_after=None,
            )
            state = {
                "project": {"name": "demo", "root": str(proj), "type": "gwas"},
                "plan": {
                    "stages": [{
                        "stage_id": "stage1", "name": "质控",
                        "baseline_refs": ["inputs/ref-gwas.tsv"], "script_paths": [],
                        "expected_artifacts": ["reports/stage1.md"], "checklist": ["样本数复核"],
                    }],
                    "cursor": 0,
                },
                "stage_runtime": {"stage_id": "stage1", "round": 1, "status": "done", "blockers": []},
                "executor_claims": {},
                "blockers": [],
                "report_paths": {},
            }
            first = audit_nodes.audit_step_node(state, ctx)
            calls_after_first = int(ctx.model.call_count)
            # 真实图里重入时拿到的是"已合并"的状态；这里照同样的形态再进一次
            merged = {**state, **first}
            second = audit_nodes.audit_step_node(merged, ctx)
            calls_after_second = int(ctx.model.call_count)
            third = audit_nodes.run_audit(
                "step",
                {
                    "baseline_paths": ["inputs/ref-gwas.tsv"],
                    "target_dir": "reports/",
                    "step_checklist": ["样本数复核"],
                    "project_type": "gwas",
                },
                ctx=ctx,
                stage_id="stage1",
                round_no=1,
            )

        self.assertEqual(len(first["audit_runs"]), 1)
        self.assertEqual(second, {}, "同一轮重复进入应当直接返回空更新")
        self.assertEqual(calls_after_second, calls_after_first, "重复进入不该再调模型")
        self.assertTrue(third["reused"], "同 thread 已完成审核要复用")
        self.assertEqual(third["verdict"], "通过")
        self.assertEqual(calls_after_second, int(ctx.model.call_count), "复用不得再调模型")


    def test_new_run_does_not_reuse_previous_audit(self) -> None:
        """MF-4：`--new-run` 之后审核必须真重跑，不许命中上一轮的 thread。"""
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        state_dir = tmp_path / "state"
        with H.env(**H.standard_env(tmp_path, script="audit_pass.toml")):
            code, _out, err = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "gwas",
            ])
            self.assertEqual(code, 0, err)
            first_threads = H.audit_threads(state_dir)
            first_state = H.state_of(state_dir)
            self.assertEqual(len(first_threads), 4, first_threads)

            code2, _out2, err2 = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "gwas", "--new-run",
            ])
            self.assertEqual(code2, 0, f"--new-run 应当能再跑一轮：{err2}")
            second_threads = H.audit_threads(state_dir)
            from bioinfo_team.runtime import runner as runner_mod

            new_threads = [item for item in second_threads if item not in first_threads]
            run_prefix = new_threads[0].split("::", 1)[0]
            second_state = runner_mod.peek_state(state_dir, run_prefix)

        # 第一轮那 4 个 thread 原样还在
        for item in first_threads:
            self.assertIn(item, second_threads)
        self.assertEqual(len(new_threads), 4, f"第二轮该有独立命名空间的 4 个 thread：{new_threads}")
        self.assertRegex(run_prefix, r"^proj:demo#\d+$", "新跑的主图 thread 要带 #<n>")
        self.assertTrue(all(item.startswith(run_prefix + "::") for item in new_threads), new_threads)

        runs = second_state["audit_runs"]
        self.assertEqual(len(runs), 4, runs)
        self.assertEqual({item["run_id"] for item in runs}, {run_prefix}, "台账要带本轮 run_id")
        self.assertTrue(all(item["checkpoint_id"] for item in runs), "第二轮是真重跑，不是复用")
        self.assertEqual({item["thread_id"] for item in runs}, set(new_threads))
        # 第一轮的 thread 与第二轮的 thread 完全不重叠（不是"跳过但记通过"）
        self.assertFalse(
            {item["thread_id"] for item in first_state["audit_runs"]} & {item["thread_id"] for item in runs}
        )
        self.assertTrue((proj / "reports" / "工作报告__run2.md").is_file())


    def test_blocked_second_run_keeps_first_run_artifacts(self) -> None:
        """NF-2：run1 通过 → run2 阻断；run1 的审核报告与收工报告一个字都不能被改。"""
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        state_dir = tmp_path / "state"
        reports = proj / "reports"
        with H.env(**H.standard_env(tmp_path, script="audit_pass.toml")):
            code1, _out1, err1 = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "gwas",
            ])
            self.assertEqual(code1, 0, err1)
            first_audit = (reports / "审核1-stage1-r1.md").read_bytes()
            first_done = (reports / "工作报告.md").read_bytes()
            first_stage = (reports / "stage1.md").read_bytes()
            first_state = H.state_of(state_dir)
            first_paths = dict(first_state["report_paths"])

        with H.env(**H.standard_env(tmp_path, script="audit_final_escalate3.toml")):
            code2, _out2, err2 = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "gwas", "--new-run",
            ])
            self.assertEqual(code2, 1, f"第二轮（终审升级）必须阻断：{err2}")
            status = H.run_cli(["status", "--project", "demo"])

        # run1 的产物原样（字节级）：收工报告被归档到 reports/archive/run1/，内容不变
        self.assertEqual((reports / "审核1-stage1-r1.md").read_bytes(), first_audit,
                         "run2 不许覆盖 run1 的审核报告")
        self.assertEqual((reports / "archive" / "run1" / "工作报告.md").read_bytes(), first_done,
                         "run2 不许改 run1 的收工报告（只允许归档换位置）")
        self.assertFalse((reports / "工作报告.md").is_file(),
                         "run2 启动时要把上一轮的完成报告归档走")
        self.assertEqual(first_paths["audit:step:stage1:r1"], "reports/审核1-stage1-r1.md")
        self.assertEqual(first_paths["工作报告"], "reports/工作报告.md")
        # NF-2 边界：执行体阶段报告也按 run 分家，run1 那份一个字节都不许动
        self.assertEqual((reports / "stage1.md").read_bytes(), first_stage,
                         "run1 的 reports/stage1.md 被 run2 覆盖了")

        # run2 自己的报告带 __run2 后缀，且只有"未完成"那份
        names = {path.name for path in reports.iterdir() if path.is_file()}
        self.assertIn("审核1-stage1-r1__run2.md", names)
        self.assertIn("工作报告-未完成__run2.md", names)
        self.assertIn("stage1__run2.md", names, "run2 的阶段报告要带 __run2")
        self.assertNotIn("工作报告__run2.md", names, "阻断轮绝不能写已完成报告")

        # report_paths / status 指向的是当前 run 那份
        run2_state = runner_mod.peek_state(state_dir, "proj:demo#1")
        self.assertEqual(run2_state["report_paths"]["executor:stage1:r1"], "reports/stage1__run2.md")

        # status 看的是最新一轮，不能显示旧的"已完成"
        out = status[1]
        self.assertIn("run 2", out)
        self.assertIn("blocked", out)
        self.assertIn("工作报告-未完成__run2.md", out)
        self.assertIn("stage1__run2.md", out)


if __name__ == "__main__":
    unittest.main()

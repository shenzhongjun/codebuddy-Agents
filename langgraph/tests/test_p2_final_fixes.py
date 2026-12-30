"""整改三（NF-3 / NF-5 / NF-6 / NF-7 + 两个附带项）的端到端与单元证据。"""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import _p1_harness as H

from bioinfo_team.policy import paths as path_policy
from bioinfo_team.runtime import checkpointer, runner


class StageIdCase(unittest.TestCase):
    """NF-3：阶段 ID 允许短横，四处（正则/路径/解析/计划校验）口径一致。"""

    def test_stage_id_with_dash_is_legal(self) -> None:
        self.assertEqual(path_policy.check_stage_id("stage-1"), "stage-1")
        self.assertEqual(path_policy.stage_report_path("stage-1"), "reports/stage-1.md")
        self.assertEqual(path_policy.stage_report_path("stage-1", 2), "reports/stage-1_r2.md")
        self.assertEqual(path_policy.stage_report_path("stage-1", 2, 2), "reports/stage-1_r2__run2.md")
        self.assertEqual(path_policy.audit_step_report_path("stage-1", 1), "reports/审核1-stage-1-r1.md")

    def test_resolve_run_path_four_combinations(self) -> None:
        cases = {
            "reports/stage-1.md": "reports/stage-1__run2.md",
            "reports/stage-1_r2.md": "reports/stage-1_r2__run2.md",
            "reports/stage1.md": "reports/stage1__run2.md",
            "reports/stage1_r2.md": "reports/stage1_r2__run2.md",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assertEqual(path_policy.resolve_run_path(source, 2), expected)
        # 首轮不加后缀；已带 __run<n> 的不重复加；非 reports/*.md 原样
        self.assertEqual(path_policy.resolve_run_path("reports/stage-1.md", 1), "reports/stage-1.md")
        self.assertEqual(path_policy.resolve_run_path("reports/stage-1__run2.md", 2),
                         "reports/stage-1__run2.md")
        self.assertEqual(path_policy.resolve_run_path("inputs/ref-gwas.tsv", 2), "inputs/ref-gwas.tsv")

    def test_dash_stage_run2_without_run1_files_not_missing(self) -> None:
        """删掉 run1 的报告后，run2 的终审期望集必须按当前 run 解析，不得误判缺件。"""
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        with H.env(**H.standard_env(tmp_path, script="audit_stage_dash.toml")):
            code1, _out1, err1 = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "gwas",
            ])
            self.assertEqual(code1, 0, err1)
            for name in ("stage-1.md", "审核1-stage-1-r1.md", "审核2-r1.md", "工作报告.md"):
                (proj / "reports" / name).unlink()

            code2, _out2, err2 = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "gwas", "--new-run",
            ])
            self.assertEqual(code2, 0, f"第二轮应当能跑通：{err2}")
            state2 = runner.peek_state(tmp_path / "state", "proj:demo#1")

        missing = state2["final_audit"]["deliverable_diff"]["missing"]
        self.assertEqual(missing, [], f"run1 文件删了不该算缺件：{missing}")
        self.assertEqual(state2["report_paths"]["executor:stage-1:r1"], "reports/stage-1__run2.md")
        self.assertTrue((proj / "reports" / "stage-1__run2.md").is_file())


class AuditLedgerMissingCase(unittest.TestCase):
    """NF-6：只删/挪审核库 → 台账不能当成"已审过"，必须重审并明确报缺失。"""

    def test_deleted_audit_db_is_reported_and_reaudited(self) -> None:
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
            status_ok = H.run_cli(["status", "--project", "demo"])
            self.assertEqual(status_ok[0], 0)
            self.assertNotIn("审核存档：缺失", status_ok[1])

            (state_dir / "checkpoints_audit.sqlite").rename(state_dir / "checkpoints_audit.sqlite.bak")

            status_bad = H.run_cli(["status", "--project", "demo"])
            show_bad = H.run_cli(["audit", "show", "--project", "demo"])
            doctor_bad = H.run_cli(["doctor"])

        self.assertIn("审核存档：缺失", status_bad[1], status_bad[1])
        self.assertNotEqual(show_bad[0], 0, "审核存档缺失时 audit show 要非零退出")
        self.assertIn("审核存档缺失，需重审", show_bad[1])
        self.assertNotIn("findings：（无）", show_bad[1], "缺档时不许说 findings（无）")
        self.assertNotEqual(doctor_bad[0], 0, "doctor 对「台账有、审核库没有」必须报错")
        self.assertIn("找不到审核存档", doctor_bad[1])

    def test_ledger_without_audit_thread_forces_reaudit(self) -> None:
        """台账说有、审核库里没有 → 节点不许跳过，必须重审（audit_state=reaudited）。"""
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
            state = H.state_of(state_dir)
            audit_runs = list(state["audit_runs"])

            # 把审核库挪走：台账还在，存档没了
            (state_dir / "checkpoints_audit.sqlite").rename(state_dir / "checkpoints_audit.sqlite.bak")

            from bioinfo_team.graph.audit import nodes as audit_nodes

            ctx = runner.RunContext.build(
                project_name="demo", project_type="gwas", project_root=proj,
                provider="mock", script_path=H.MOCK_DIR / "audit_pass.toml",
                state_dir=state_dir, repo_root=H.REPO_ROOT,
                manifest_path=None, mode="resume", force=False, crash_after=None,
            )
            ctx.parent_thread = "proj:demo"
            ctx.run_no = 1
            ctx.run_instance = str(state["run"]["instance"])

            replayed = dict(state)
            replayed["plan"] = {**(state.get("plan") or {}), "cursor": 0}
            replayed["audit_runs"] = [item for item in audit_runs if item["stage_id"] == "stage1"]
            replayed["stage_runtime"] = {"stage_id": "stage1", "round": 1, "status": "done", "blockers": []}

            update = audit_nodes.audit_step_node(replayed, ctx)

        self.assertEqual(update.get("audit_state"), "reaudited", "台账有、存档没 → 必须重审")
        self.assertTrue(update.get("audit_runs"), "重审要重新写台账")
        self.assertTrue(checkpointer.audit_thread_present(state_dir, update["audit_runs"][0]["thread_id"]),
                        "重审后审核库里要重新有这条 thread")


class InstanceMigrationCase(unittest.TestCase):
    """NF-5：v2/v3 旧存档缺 run.instance → 生成一次并写回，后续 resume 复用同一个。"""

    def test_missing_instance_is_migrated_once(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        state_dir = tmp_path / "state"
        env = H.standard_env(tmp_path, script="audit_pass.toml")
        env["BIOINFO_TEAM_CRASH_AFTER"] = "executor:stage1"
        env["PYTHONPATH"] = str(H.DRAFT_ROOT / "src")
        # 崩溃注入走子进程：节点里是 os._exit(9)，直接在测试进程里会把整个用例运行器带走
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

        with H.env(**H.standard_env(tmp_path, script="audit_pass.toml")):

            # 模拟旧存档：把 run.instance 抹掉
            store = checkpointer.open_store(state_dir)
            try:
                from bioinfo_team.graph import main as graph_main

                graph = graph_main.build_graph(ctx=runner.RunContext.unbound(), checkpointer=store.saver)
                config = {"configurable": {"thread_id": "proj:demo"}}
                snapshot = graph.get_state(config)
                run_info = dict((snapshot.values or {}).get("run") or {})
                run_info.pop("instance", None)
                graph.update_state(config, {"run": run_info})
            finally:
                store.close()

            code_resume, _out2, err2 = H.run_cli(["resume", "--project", "demo"])
            self.assertEqual(code_resume, 0, err2)
            first = H.state_of(state_dir)["run"]["instance"]
            self.assertTrue(first, "resume 时要补上 instance 并写回")

            code_again, _out3, _err3 = H.run_cli(["resume", "--project", "demo"])
            second = H.state_of(state_dir)["run"]["instance"]
            self.assertIn(code_again, (0, 1), "已跑完的 thread 再次 resume 不该崩")
            self.assertEqual(first, second, "instance 必须落盘复用，不能每次换新的")

            doctor = H.run_cli(["doctor"])
        self.assertEqual(doctor[0], 0, doctor[1])
        self.assertIn("双向一致（无 stale、无缺失）", doctor[1], "迁移后不该误报 stale")


class RunNumberingCase(unittest.TestCase):
    """NF-7：主库被删后 run 序号接着 max+1；旧"已完成"报告归档，不当本轮结果。"""

    def test_deleted_main_db_continues_run_numbering(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        state_dir = tmp_path / "state"
        with H.env(**H.standard_env(tmp_path, script="audit_pass.toml")):
            code1, _o1, e1 = H.run_cli(["run", "--project", "demo", "--root", str(proj), "--type", "gwas"])
            self.assertEqual(code1, 0, e1)
            first_done = (proj / "reports" / "工作报告.md").read_bytes()

            code2, _o2, e2 = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "gwas", "--new-run",
            ])
            self.assertEqual(code2, 0, f"第二轮应当通过：{e2}")
            self.assertTrue((proj / "reports" / "工作报告__run2.md").is_file())
            self.assertFalse((proj / "reports" / "工作报告.md").is_file(),
                             "run1 的完成报告要归档，不能留在「当前」位置")
            archived = proj / "reports" / "archive" / "run1" / "工作报告.md"
            self.assertTrue(archived.is_file(), "旧完成报告要归档到 reports/archive/run1/")
            self.assertEqual(archived.read_bytes(), first_done, "归档只换位置，内容不许改")

            (state_dir / "checkpoints.sqlite").rename(state_dir / "checkpoints.sqlite.bak")
            code3, out3, e3 = H.run_cli(["run", "--project", "demo", "--root", str(proj), "--type", "gwas"])
            self.assertEqual(code3, 0, f"删主库后重跑应当能跑通：{e3}")
            status = H.run_cli(["status", "--project", "demo"])

        self.assertIn("thread_id=proj:demo#2", out3, f"run 号要接着 max+1：{out3[:200]}")
        self.assertIn("run 3", status[1])
        self.assertTrue((proj / "reports" / "工作报告__run3.md").is_file())
        self.assertIn("工作报告__run3.md", status[1])


class SupervisorDocIsolationCase(unittest.TestCase):
    """附带：`--new-run --force` 也要 run 隔离 supervisor 三件套。"""

    def test_supervisor_docs_are_run_scoped(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        with H.env(**H.standard_env(tmp_path, script="audit_pass.toml")):
            code1, _o1, e1 = H.run_cli(["run", "--project", "demo", "--root", str(proj), "--type", "gwas"])
            self.assertEqual(code1, 0, e1)
            first = {name: (proj / "supervisor" / name).read_bytes()
                     for name in ("需求表.md", "计划书.md", "派活-stage1.md")}

            code2, _o2, e2 = H.run_cli([
                "run", "--project", "demo", "--root", str(proj), "--type", "gwas",
                "--new-run", "--force",
            ])
            self.assertEqual(code2, 0, e2)

        for name, payload in first.items():
            self.assertEqual((proj / "supervisor" / name).read_bytes(), payload,
                             f"run1 的 supervisor/{name} 被覆盖了")
        for name in ("需求表__run2.md", "计划书__run2.md", "派活-stage1__run2.md"):
            self.assertTrue((proj / "supervisor" / name).is_file(), f"run2 应当写 {name}")

    def test_status_audit_threads_is_per_run(self) -> None:
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        tmp_path = Path(tmp.name)
        proj = H.copy_project(tmp_path)
        with H.env(**H.standard_env(tmp_path, script="audit_pass.toml")):
            H.run_cli(["run", "--project", "demo", "--root", str(proj), "--type", "gwas"])
            H.run_cli(["run", "--project", "demo", "--root", str(proj), "--type", "gwas", "--new-run"])
            status = H.run_cli(["status", "--project", "demo"])

        self.assertIn("本轮 4 个 thread / 全库 8 个", status[1], status[1])


if __name__ == "__main__":
    unittest.main()

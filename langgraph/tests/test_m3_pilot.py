"""M3 离线契约测试：甲基化 285K 试点（配置参数化、白名单、受控写、SLURM 幂等、交接与终审硬拦）。

全程 Mock/临时目录/假 SLURM 子进程，不碰真模型、不碰真 SLURM、不碰 /mnt 真实数据。
"""

from __future__ import annotations

import json
import tempfile
import textwrap
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from bioinfo_team.audit import brief as brief_mod
from bioinfo_team.graph.audit import nodes as audit_nodes
from bioinfo_team.models.base import ChatResponse
from bioinfo_team.nodes import executor as executor_mod
from bioinfo_team.nodes import handoff as handoff_mod
from bioinfo_team.policy import commands as cmd_policy
from bioinfo_team.policy import pilot as pilot_mod
from bioinfo_team.tools import jobs as jobs_mod
from bioinfo_team.tools import registry
from bioinfo_team.tools import reports as reports_tool

MM285K_SAMPLE = textwrap.dedent(
    """\
    #!/usr/bin/env Rscript
    library(sesame)
    project_id = 's36'
    covars <- NULL
    comparisons <- list(
      c("B", "A"),
      c("C", "A"),
      c("D", "A")
    )
    cat("other logic unchanged\\n")
    """
)


def _make_project(tmp: str) -> tuple[Path, Path, pilot_mod.PilotConfig]:
    base = Path(tmp)
    repo = base / "repo"
    (repo / "skills" / "bioinfo-executor" / "references").mkdir(parents=True)
    (repo / "skills" / "bioinfo-executor" / "references" / "甲基化关键点.md").write_text(
        "甲基化 SOP：Rscript 绝对路径、rawdata 只读。\n", encoding="utf-8"
    )
    src = base / "mm285k.R"
    src.write_text(MM285K_SAMPLE, encoding="utf-8")
    rscript = base / "bin" / "Rscript"
    rscript.parent.mkdir(parents=True)
    rscript.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    rscript.chmod(0o755)
    check_py = base / "check_methylation.py"
    check_py.write_text("print('ok')\n", encoding="utf-8")
    raw_dir = base / "external_raw"
    raw_dir.mkdir()
    (raw_dir / "2101_R01C01_Grn.idat").write_bytes(b"idat")

    root = base / "proj"
    (root / "rawdata").mkdir(parents=True)
    (root / "reports").mkdir()
    (root / "workspace" / "shell").mkdir(parents=True)

    out_root = "3.数据结果_s12"
    expected_lines = {"sample_info.txt": 2, f"{out_root}/QC/MouseQC.xls": 3}
    cfg = pilot_mod.PilotConfig(
        source_script=src,
        rscript=rscript,
        project_id="s12",
        comparisons=(("T5224", "Young"), ("Ctrl", "Young")),
        extra_read_dirs=(raw_dir,),
        extra_read_files=(src, check_py),
        extra_scripts=(check_py,),
        expected_lines=tuple(sorted(expected_lines.items())),
        job_poll_interval_s=0.01,
        job_wait_max_s=30,
        job_pd_max_s=30,
    )
    return root, repo, cfg


def _sample_tsv() -> str:
    return (
        "SentrixBarcode_A\tSentrixPosition_A\tSample_Name\tSample_Group\n"
        "210107930038\tR01C01\tYOUNG-1\tYoung\n"
    )


def _carrier(cfg: pilot_mod.PilotConfig, root: Path) -> str:
    return (
        "#!/bin/bash\n"
        "#SBATCH --job-name=mm285k_lg_s12\n"
        "#SBATCH --partition=long\n"
        "#SBATCH --cpus-per-task=8\n"
        "#SBATCH --mem=32G\n"
        "set -euo pipefail\n"
        f'cd "{root}"\n'
        f'"{cfg.rscript}" {cfg.snapshot_rel}\n'
    )


class PilotConfigAndSnapshotCase(unittest.TestCase):
    def test_render_snapshot_changes_only_two_blocks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, _repo, cfg = _make_project(tmp)
            text = pilot_mod.render_snapshot(MM285K_SAMPLE, cfg)
            self.assertIn("project_id = 's12'", text)
            self.assertIn('c("T5224", "Young"),', text)
            self.assertIn('c("Ctrl", "Young")', text)
            self.assertNotIn('c("Ctrl", "Young"),', text, "最后一组比较不能带尾逗号，否则 R 报错")
            self.assertIn("other logic unchanged", text)

    def test_toml_loader_and_context_profile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, repo, cfg = _make_project(tmp)
            toml_path = Path(tmp) / "pilot.toml"
            toml_path.write_text(
                "\n".join([
                    "[pilot]",
                    f'source_script = "{cfg.source_script}"',
                    f'rscript = "{cfg.rscript}"',
                    'project_id = "s12"',
                    'comparisons = [["T5224", "Young"], ["Ctrl", "Young"]]',
                    f'extra_read_dirs = ["{cfg.extra_read_dirs[0]}"]',
                    f'extra_scripts = ["{cfg.extra_scripts[0]}"]',
                    'job_poll_interval_s = 0.01',
                    '',
                    '[pilot.expected_lines]',
                    '"sample_info.txt" = 2',
                    f'"{cfg.out_root}/QC/MouseQC.xls" = 3',
                ]),
                encoding="utf-8",
            )
            loaded = pilot_mod.load_pilot_config(toml_path)
            self.assertEqual(loaded.project_id, "s12")
            self.assertEqual(loaded.out_root, "3.数据结果_s12")
            self.assertEqual(loaded.snapshot_rel, "mm285k_s12_snapshot.R")

            with mock.patch("bioinfo_team.runtime.runner.model_registry.resolve_model") as m_res:
                m_res.return_value = SimpleNamespace(provider="mock", fake_now="2026-01-01T00:00:00", build=lambda: object())
                from bioinfo_team.runtime.runner import RunContext

                ctx = RunContext.build(
                    project_root=root, project_name="p", project_type="methylation",
                    provider="mock", script_path=None, state_dir=Path(tmp) / "state",
                    repo_root=repo, manifest_path=None, mode="fresh", force=False,
                    crash_after=None, pilot_config_path=toml_path,
                )
            self.assertEqual(ctx.executor_profile, "executor_pilot")
            self.assertFalse(ctx.executor_fixed)
            self.assertEqual(ctx.audit_deliverable_dir, "3.数据结果_s12")
            self.assertIsNotNone(ctx.pilot_config)


class PilotPolicyCase(unittest.TestCase):
    def test_shell_policy_tight_allowlist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, _repo, cfg = _make_project(tmp)
            snap = root / cfg.snapshot_rel
            snap.write_text("project_id = 's12'\n", encoding="utf-8")

            # 正确解释器绝对路径 + 参数化快照 → 允许
            ok = cmd_policy.check_shell(f"{cfg.rscript} {cfg.snapshot_rel}", root, "pilot", pilot_cfg=cfg)
            self.assertTrue(ok.allowed, ok)
            # 裸 Rscript / /usr/bin/Rscript → 拒绝
            for cmd in (f"Rscript {cfg.snapshot_rel}", f"/usr/bin/Rscript {cfg.snapshot_rel}"):
                d = cmd_policy.check_shell(cmd, root, "pilot", pilot_cfg=cfg)
                self.assertFalse(d.allowed, cmd)
                self.assertEqual(d.rule, "pilot_rscript_path")
            # 直接跑源脚本（默认 s36 参数）→ 拒绝
            d_src = cmd_policy.check_shell(f"{cfg.rscript} {cfg.source_script}", root, "pilot", pilot_cfg=cfg)
            self.assertFalse(d_src.allowed)
            self.assertEqual(d_src.rule, "pilot_script_not_approved")
            # 外部只读文件可 cat，未批准路径拒绝
            self.assertTrue(cmd_policy.check_shell(f"cat {cfg.source_script}", root, "pilot", pilot_cfg=cfg).allowed)
            self.assertFalse(cmd_policy.check_shell("cat /etc/passwd", root, "pilot", pilot_cfg=cfg).allowed)
            # rawdata 软链接指向外部批准目录：可读不可删
            self.assertFalse(cmd_policy.check_shell('find rawdata -name "*.idat" -delete', root, "pilot", pilot_cfg=cfg).allowed)
            # 内联代码 / 重定向 / --wrap 全拒
            for bad in (
                'python3 -c "print(1)"',
                f"{cfg.rscript} {cfg.snapshot_rel} > out.log",
                'sbatch --wrap="ls"',
                f"python3 {Path(tmp) / 'mm285k.R'}",
            ):
                self.assertFalse(cmd_policy.check_shell(bad, root, "pilot", pilot_cfg=cfg).allowed, bad)
            self.assertTrue(cmd_policy.check_shell(f"python3 {cfg.extra_scripts[0]}", root, "pilot", pilot_cfg=cfg).allowed)


class PilotToolsCase(unittest.TestCase):
    def test_skill_read_jail_and_profile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, repo, _cfg = _make_project(tmp)
            ctx = SimpleNamespace(project_root=str(root), repo_root=str(repo))
            p = registry.profile("executor_pilot")
            res = registry.execute("skill.read", {"path": "bioinfo-executor/references/甲基化关键点.md"}, ctx, "executor_pilot")
            self.assertTrue(res.ok, res.error)
            self.assertIn("甲基化 SOP", res.data["content"])
            for bad in ("../../etc/passwd", "/etc/passwd", "skills/../../policy/capabilities.toml"):
                r = registry.execute("skill.read", {"path": bad}, ctx, "executor_pilot")
                self.assertFalse(r.ok, bad)
            denied = registry.execute("skill.read", {"path": "bioinfo-executor/SKILL.md"}, ctx, "executor")
            self.assertFalse(denied.ok)
            self.assertEqual(denied.rule, "tool_not_allowed")
            self.assertEqual(p["shell"], "pilot")

    def test_workspace_write_and_snapshot_tools(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, _repo, cfg = _make_project(tmp)
            ctx = SimpleNamespace(project_root=str(root), pilot_config=cfg, force=False)

            bad_headers = [
                "A\tB\n1\t2\n",
                "SentrixBarcode_A\tSentrixPosition_A\tSample_Name\tSample_Group\n1\tR01\tS1\t1Group\n",
                "SentrixBarcode_A\tSentrixPosition_A\tSample_Name\tSample_Group\n1\tR01\tS1\tG\n1\tR01\tS1\tG\n",
            ]
            for bad in bad_headers:
                r = registry.execute("workspace.write", {"path": "sample_info.txt", "content": bad}, ctx, "executor_pilot")
                self.assertFalse(r.ok, bad)
                self.assertEqual(r.rule, "pilot_write_rule")
                self.assertFalse(executor_mod._should_stop(r.rule, tool_name="workspace.write"))

            ok1 = registry.execute("workspace.write", {"path": "sample_info.txt", "content": _sample_tsv()}, ctx, "executor_pilot")
            self.assertTrue(ok1.ok, ok1.error)
            # 已落盘样本表不允许不同内容覆盖
            conflict = registry.execute(
                "workspace.write", {"path": "sample_info.txt", "content": _sample_tsv().replace("Young", "Old")},
                ctx, "executor_pilot",
            )
            self.assertFalse(conflict.ok)
            self.assertEqual(conflict.rule, "pilot_write_conflict")

            self.assertFalse(registry.execute("workspace.write", {"path": "rawdata/a.txt", "content": "x"}, ctx, "executor_pilot").ok)
            self.assertFalse(registry.execute("workspace.write", {"path": "mm285k_custom.R", "content": "x"}, ctx, "executor_pilot").ok)

            bad_carrier = registry.execute(
                "workspace.write",
                {"path": "workspace/shell/run.sh", "content": "#SBATCH --job-name=x\nrm -rf rawdata\nRscript mm285k.R\n"},
                ctx, "executor_pilot",
            )
            self.assertFalse(bad_carrier.ok)
            self.assertEqual(bad_carrier.rule, "pilot_write_rule")

            good_carrier = registry.execute(
                "workspace.write", {"path": "workspace/shell/run.sh", "content": _carrier(cfg, root)},
                ctx, "executor_pilot",
            )
            self.assertTrue(good_carrier.ok, good_carrier.error)

            # pipeline.snapshot 不接受任何自定义参数；空参调用成功
            extra_arg = registry.execute("pipeline.snapshot", {"project_id": "hack"}, ctx, "executor_pilot")
            self.assertFalse(extra_arg.ok)
            self.assertEqual(extra_arg.rule, "unknown_arg")
            snap = registry.execute("pipeline.snapshot", {}, ctx, "executor_pilot")
            self.assertTrue(snap.ok, snap.error)
            self.assertTrue((root / cfg.snapshot_rel).is_file())
            self.assertTrue((root / "workspace/markers" / f"pipeline_snapshot_{cfg.project_id}.json").is_file())


class JobToolsCase(unittest.TestCase):
    def test_submit_idempotent_and_wait_terminal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, _repo, cfg = _make_project(tmp)
            carrier = root / "workspace" / "shell" / "run.sh"
            carrier.write_text(_carrier(cfg, root), encoding="utf-8")
            ctx = SimpleNamespace(project_root=str(root), pilot_config=cfg, force=False)
            p = registry.profile("executor_pilot")

            calls: list[list[str]] = []

            def fake_run(argv, cwd=None, timeout=30):
                calls.append(list(argv))
                if argv[0] == "sbatch":
                    return 0, "901;cluster\n", ""
                if argv[0] == "squeue":
                    return 0, "", ""
                return 1, "", ""

            with mock.patch.object(jobs_mod, "_run_cmd", side_effect=fake_run), \
                 mock.patch.object(jobs_mod, "_job_status", return_value=("RUNNING", "")):
                r1 = registry.execute("job.submit", {"script": "workspace/shell/run.sh"}, ctx, "executor_pilot")
                self.assertTrue(r1.ok, r1.error)
                self.assertEqual(r1.data["job"]["job_id"], "901")
                r2 = registry.execute("job.submit", {"script": "workspace/shell/run.sh"}, ctx, "executor_pilot")
                self.assertTrue(r2.ok)
                self.assertTrue(r2.data["job"]["reused"])
            sbatch_calls = [c for c in calls if c[0] == "sbatch"]
            self.assertEqual(len(sbatch_calls), 1, "第二次投递必须查重命中，不能再调 sbatch")

            states = iter([("PENDING", ""), ("RUNNING", ""), ("COMPLETED", "0:0")])
            with mock.patch.object(jobs_mod, "_job_status", side_effect=lambda _jid: next(states)):
                w = registry.execute("job.wait", {"job_id": "901"}, ctx, "executor_pilot")
            self.assertTrue(w.ok, w.text)
            self.assertEqual(w.data["job"]["state"], "COMPLETED")
            self.assertEqual(w.data["job"]["exit_code"], "0")
            self.assertNotIn("stdout", json.dumps(w.data))

            with mock.patch.object(jobs_mod, "_job_status", return_value=("FAILED", "1:0")):
                bad = registry.execute("job.wait", {"job_id": "902"}, ctx, "executor_pilot")
            self.assertFalse(bad.ok)
            self.assertEqual(bad.rule, "job_failed")
            self.assertFalse(executor_mod._should_stop(bad.rule, tool_name="job.wait"))
            _ = p


class HandoffAndAuditPilotCase(unittest.TestCase):
    def _ctx(self, root: Path, repo: Path, cfg: pilot_mod.PilotConfig) -> SimpleNamespace:
        return SimpleNamespace(project_root=str(root), repo_root=str(repo), run_no=1, pilot_config=cfg, json_retries=0)

    def _write_good_outputs(self, root: Path, cfg: pilot_mod.PilotConfig) -> None:
        (root / "sample_info.txt").write_text(_sample_tsv(), encoding="utf-8")
        qc = root / cfg.out_root / "QC" / "MouseQC.xls"
        qc.parent.mkdir(parents=True, exist_ok=True)
        qc.write_text("h1\th2\na\t1\nb\t2\n", encoding="utf-8")

    def _state(self, root: Path, expected: list[str], claim: dict | None = None) -> dict:
        return {
            "project": {"name": "p", "type": "methylation", "root": str(root)},
            "plan": {"stages": [{"stage_id": "stage1", "name": "跑285K", "checklist": ["核对行数"], "expected_artifacts": expected}], "cursor": 0},
            "stage_runtime": {"stage_id": "stage1", "round": 1, "status": "running"},
            "executor_claims": {"stage1": claim or {"abs_paths": ["/fake"], "self_check": {}}},
            "artifacts": [],
        }

    def test_handoff_checks_disk_files_and_baseline_lines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, repo, cfg = _make_project(tmp)
            ctx = self._ctx(root, repo, cfg)
            expected = ["sample_info.txt", f"{cfg.out_root}/QC/MouseQC.xls", "reports/stage1.md"]
            st = self._state(root, expected)
            self._write_good_outputs(root, cfg)
            # 报告还没写 → 缺 reports/stage1.md → rework
            r1 = handoff_mod.validate_handoff(st, ctx)
            self.assertFalse(r1["handoff_checks"][0]["ok"])
            self.assertEqual(r1["stage_runtime"]["status"], "rework")
            self.assertTrue(any("reports/stage1.md" in m for m in r1["handoff_checks"][0]["missing"]))

            reports_tool.write_text(str(root), "reports/stage1.md", "报告\n", produced_by="executor", kind="报告")
            # 行数被破坏（模拟跑错参数）→ rework
            (root / cfg.out_root / "QC" / "MouseQC.xls").write_text("only\none\n", encoding="utf-8")
            r_bad = handoff_mod.validate_handoff(st, ctx)
            self.assertEqual(r_bad["stage_runtime"]["status"], "rework")
            self.assertTrue(any("MouseQC.xls" in m and "行数" in m for m in r_bad["handoff_checks"][0]["missing"]))

            self._write_good_outputs(root, cfg)
            r_ok = handoff_mod.validate_handoff(st, ctx)
            self.assertTrue(r_ok["handoff_checks"][0]["ok"], r_ok)
            self.assertEqual(r_ok["stage_runtime"]["status"], "done")
            abs_paths = r_ok["executor_claims"]["stage1"]["abs_paths"]
            self.assertTrue(all(Path(p).is_absolute() and Path(p).is_file() for p in abs_paths), abs_paths)

    def test_compute_diff_and_verdict_catch_injected_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, repo, cfg = _make_project(tmp)
            ctx = self._ctx(root, repo, cfg)
            ctx.reference_dir = ""
            ctx.audit_deliverable_dir = cfg.out_root
            expected = ["sample_info.txt", f"{cfg.out_root}/QC/MouseQC.xls"]
            brief = {
                "baseline_paths": [f"{cfg.out_root}/QC/MouseQC.xls", "sample_info.txt"],
                "target_dir": cfg.out_root + "/",
                "step_checklist": ["核对 MouseQC.xls 行数"],
                "project_type": "methylation",
            }
            # brief 四键规范化 + independence.check_read 全部通过
            brief_mod.normalize(brief, root=root)

            self._write_good_outputs(root, cfg)
            acfg = audit_nodes.AuditContext(
                family="final", ctx=ctx, stage_id="stage1", round_no=1,
                deliverable_dir=cfg.out_root, expected_artifacts=expected, requirement_items=[],
                claim_paths=[str(root / "sample_info.txt")],
            )
            good = audit_nodes.compute_diff({"evidence": []}, acfg)
            self.assertEqual(good["deliverable_diff"]["missing"], [], good)
            self.assertEqual(good["deliverable_diff"]["mismatch"], [], good)
            self.assertTrue(all(c["ok"] for c in good["numbers"]["baseline_line_checks"]))

            # 模型 verdict 节点被 patch 成坚持说“通过”
            fake_payload = {"verdict": "通过", "findings": [], "evidence": ["file -> ok"]}
            with mock.patch.object(audit_nodes, "model_json_turn", return_value=(fake_payload, [{}])):
                st_good = {"brief": brief, "evidence": good["evidence"], "deliverable_diff": good["deliverable_diff"]}
                v_good = audit_nodes.audit_verdict(st_good, acfg)
            self.assertEqual(v_good["verdict"], "通过", v_good)

            # 注入错误：删缺失/改坏行数 → 即便模型说通过，也必须判“打回”
            (root / cfg.out_root / "QC" / "MouseQC.xls").write_text("h\n", encoding="utf-8")
            bad = audit_nodes.compute_diff({"evidence": []}, acfg)
            self.assertTrue(bad["deliverable_diff"]["mismatch"])
            with mock.patch.object(audit_nodes, "model_json_turn", return_value=(fake_payload, [{}])):
                st_bad = {"brief": brief, "evidence": bad["evidence"], "deliverable_diff": bad["deliverable_diff"]}
                v_bad = audit_nodes.audit_verdict(st_bad, acfg)
            self.assertEqual(v_bad["verdict"], "打回", v_bad)
            self.assertTrue(any("MouseQC.xls" in f for f in v_bad["findings"]), v_bad)


class ExecutorPilotLoopCase(unittest.TestCase):
    def test_executor_loop_uses_pilot_profile_and_records_jobs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, repo, cfg = _make_project(tmp)
            ctx = SimpleNamespace(
                project_root=str(root), repo_root=str(repo), pilot_config=cfg,
                executor_profile="executor_pilot", executor_fixed=False,
                provider="mock", graph_version="test", run_no=1, force=False,
            )
            responses = [
                ChatResponse(text="", tool_calls=[{"id": "t1", "name": "skill.read", "args": {"path": "bioinfo-executor/references/甲基化关键点.md"}}]),
                ChatResponse(text="", tool_calls=[{"id": "t2", "name": "workspace.write", "args": {"path": "sample_info.txt", "content": _sample_tsv()}}]),
                ChatResponse(text="", tool_calls=[{"id": "t3", "name": "pipeline.snapshot", "args": {}}]),
                ChatResponse(text="", tool_calls=[{"id": "t4", "name": "workspace.write", "args": {"path": "workspace/shell/run.sh", "content": _carrier(cfg, root)}}]),
            ]
            seen_tools: list[str] = []
            turn_no = [0]

            def fake_turn(_ctx, **kwargs):
                for spec in kwargs.get("tools") or []:
                    seen_tools.append(spec["name"])
                turn_no[0] += 1
                if turn_no[0] <= len(responses):
                    return responses[turn_no[0] - 1], {"node": "executor"}
                return ChatResponse(text="已准备投递前材料"), {"node": "executor"}

            state = {
                "project": {"root": str(root), "type": "methylation"},
                "stage_runtime": {"stage_id": "stage1", "round": 1, "status": "running"},
                "plan": {"stages": [{"stage_id": "stage1", "expected_artifacts": ["sample_info.txt"], "checklist": ["核对"], "baseline_refs": []}], "cursor": 0},
            }
            with mock.patch.object(executor_mod, "model_turn", side_effect=fake_turn):
                out = executor_mod.executor(state, ctx)

            self.assertIn("job.submit", seen_tools)
            self.assertIn("job.wait", seen_tools)
            self.assertTrue((root / cfg.snapshot_rel).is_file())
            self.assertTrue((root / "sample_info.txt").is_file())
            self.assertEqual(out["stage_runtime"]["status"], "running")

    def test_pilot_fallback_report_when_model_spends_all_turns_on_wc(self) -> None:
        import os

        with tempfile.TemporaryDirectory() as tmp:
            root, repo, cfg = _make_project(tmp)
            (root / "sample_info.txt").write_text(_sample_tsv(), encoding="utf-8")
            out_dir = root / "3.数据结果_s12" / "QC"
            out_dir.mkdir(parents=True)
            (out_dir / "MouseQC.xls").write_text("h\n1\n2\n", encoding="utf-8")
            (root / "workspace" / "markers").mkdir(parents=True, exist_ok=True)
            # 投递脚本存在 + 本地 marker 已存在 → job.submit 命中查重复用 job_id=4242，不调 sbatch
            (root / "workspace" / "shell" / "run.sh").write_text(_carrier(cfg, root), encoding="utf-8")
            (root / "workspace" / "markers" / "job_submitted_run.json").write_text(
                json.dumps({"job_id": "4242", "job_name": "mm285k_lg_s12"}), encoding="utf-8"
            )
            ctx = SimpleNamespace(
                project_root=str(root), repo_root=str(repo), pilot_config=cfg,
                executor_profile="executor_pilot", executor_fixed=False,
                provider="mock", graph_version="test", run_no=1, force=False,
            )
            responses = [
                ChatResponse(text="", tool_calls=[{"id": "t1", "name": "job.submit", "args": {"script": "workspace/shell/run.sh"}}]),
                ChatResponse(text="", tool_calls=[{"id": "t2", "name": "job.wait", "args": {"job_id": "4242"}}]),
            ]
            turn_no = [0]

            def fake_turn(_ctx, **kwargs):
                turn_no[0] += 1
                if turn_no[0] <= len(responses):
                    return responses[turn_no[0] - 1], {"node": "executor"}
                return ChatResponse(text="", tool_calls=[{"id": f"w{turn_no[0]}", "name": "shell.run", "args": {"cmd": "wc -l 3.数据结果_s12/QC/MouseQC.xls"}}]), {"node": "executor"}

            state = {
                "project": {"root": str(root), "type": "methylation"},
                "stage_runtime": {"stage_id": "stage1", "round": 1, "status": "running"},
                "plan": {"stages": [{"stage_id": "stage1", "expected_artifacts": ["sample_info.txt"], "checklist": [], "baseline_refs": []}], "cursor": 0},
            }
            with mock.patch.dict(os.environ, {"BIOINFO_TEAM_EXECUTOR_MAX_TURNS": "5"}), \
                 mock.patch.object(jobs_mod, "_job_status", return_value=("COMPLETED", "0:0")), \
                 mock.patch.object(executor_mod, "model_turn", side_effect=fake_turn):
                out = executor_mod.executor(state, ctx)

            self.assertFalse([b for b in out["blockers"] if "executor:max_turns" in b], out["blockers"])
            self.assertNotEqual(out["stage_runtime"]["status"], "blocked", out["stage_runtime"])
            report = root / "reports" / "stage1.md"
            self.assertTrue(report.is_file())
            self.assertIn("自动生成", report.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()

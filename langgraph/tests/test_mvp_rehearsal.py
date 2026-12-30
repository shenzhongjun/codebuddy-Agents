"""L0 排练：用多轮工具 Mock 剧本把"2 阶段沙箱主图"整图跑一遍（0 API token）。

对应方案 §3.4 第 1 级：不只证明单节点能跑，而是证明
- 图上能走到终点（退出码 0）；
- 交接对账认执行体产物（阶段状态到 audited）；
- 审核结论能写回主 state（audit_runs / final_verdict 有值）。

同一份剧本跑两种形态：
- `EXECUTOR_FIXED=1`：M0 真跑形态（执行体走固定只读清单）；
- `EXECUTOR_FIXED=0`：M1 形态预演（执行体自己多轮调只读工具并写阶段报告）。
"""

from __future__ import annotations

import unittest
from pathlib import Path

import _p1_harness as H

SCRIPT = "mvp_m0_rehearsal.toml"


def make_sandbox(root: Path) -> Path:
    """按方案 §5 的"确定能读懂的沙箱项目"建一个最小 GWAS 只读复核项目。"""
    proj = Path(root) / "mvp-gwas-tmpl"
    (proj / "inputs").mkdir(parents=True)
    (proj / "deliverable").mkdir()
    (proj / "inputs" / "requirement.md").write_text(
        "# 只读复核需求（已确认，无歧义）\n"
        "- 项目类型：GWAS；本次只做两个阶段的只读复核，不跑任何生信分析脚本。\n"
        "- 阶段1：核对样本文件 inputs/sample.fam 的行数是否为 200。\n"
        "- 阶段2：核对 inputs/lambda.txt 中的 lambda 数值是否在 0.9～1.1 之间。\n"
        "- 所有口径均已由用户确认，没有需要追问的歧义（ambiguities 输出 []）。\n"
        "- 每阶段只需产出框架阶段报告，不新增数据交付文件。\n",
        encoding="utf-8",
    )
    (proj / "inputs" / "sample.fam").write_text(
        "".join(f"FAM{i} IND{i} 0 0 1 1\n" for i in range(1, 201)), encoding="utf-8"
    )
    (proj / "inputs" / "lambda.txt").write_text("lambda\t1.02\n", encoding="utf-8")
    (proj / "refs.txt").write_text(
        "inputs/requirement.md\ninputs/sample.fam\ninputs/lambda.txt\n", encoding="utf-8"
    )
    return proj


class _Base(unittest.TestCase):
    def _run(self, tmp_path: Path, *, fixed: bool):
        proj = make_sandbox(tmp_path)
        env = H.standard_env(tmp_path, script=SCRIPT)
        env.update({
            "BIOINFO_TEAM_MAX_STAGES": "2",
            "BIOINFO_TEAM_AUDIT_MAX_TURNS": "3",
            "BIOINFO_TEAM_LLM_BUDGET": "40",
            "BIOINFO_TEAM_EXECUTOR_FIXED": "1" if fixed else "0",
            "BIOINFO_TEAM_EXECUTOR_MAX_TURNS": "4",
        })
        inputs_before = H.files_snapshot(proj / "inputs")
        with H.env(**env):
            code, _out, err = H.run_cli([
                "run", "--project", "mvp-m0", "--root", str(proj), "--type", "gwas",
                "--refs", str(proj / "refs.txt"),
            ])
            self.assertEqual(code, 0, f"排练没走到终点：{err[-1500:]}")
            code, out, err = H.run_cli(["status", "--project", "mvp-m0", "--json"])
            self.assertEqual(code, 0, err)
            data = H.json_out(out)
        self.assertEqual(H.files_snapshot(proj / "inputs"), inputs_before, "inputs/ 被改动了")
        return proj, data

    def _assert_full_graph(self, proj: Path, data: dict) -> None:
        self.assertEqual(data["stages_total"], 2)
        self.assertEqual([row["status"] for row in data["stages"]], ["audited", "audited"])
        self.assertEqual(data["blockers"], [])
        self.assertFalse(data["blocked"])
        self.assertEqual(data["final_verdict"], "通过")
        self.assertGreaterEqual(data["audit_runs"], 3, "2 次逐步审核 + 1 次终审都要写回主 state")
        self.assertEqual(data["provider"], "mock", "排练不该出现真模型调用")
        report = (proj / "reports" / "工作报告.md").read_text(encoding="utf-8")
        self.assertIn("已完成", report.splitlines()[0])
        for stage_id in ("stage1", "stage2"):
            self.assertTrue((proj / "reports" / f"{stage_id}.md").is_file(), f"缺 {stage_id} 阶段报告")


class RehearsalCase(_Base):
    def test_m0_fixed_executor_full_graph(self) -> None:
        with H.tmpdir() as tmp:
            proj, data = self._run(Path(tmp), fixed=True)
            self._assert_full_graph(proj, data)

    def test_m1_style_tool_loop_full_graph(self) -> None:
        with H.tmpdir() as tmp:
            proj, data = self._run(Path(tmp), fixed=False)
            self._assert_full_graph(proj, data)
            body = (proj / "reports" / "stage1.md").read_text(encoding="utf-8")
            self.assertIn("mock 排练", body, "阶段报告必须由执行体模型经 reports.write 写出")


if __name__ == "__main__":
    unittest.main()

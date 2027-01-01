"""四个投影函数：拼 prompt 的唯一入口（铁律 1 的落地点）。

约定：
- 这四个函数**只产出结构化视图**（dict），不产出 system prompt；system prompt 只能来自
  `prompts.assemble` 的 bundle（节点里通过 ctx.system_prompt(role) 取）。
- 视图里只放相对路径，绝不放绝对路径 —— 同一份输入换目录重跑，prompt 哈希必须不变。
- `audit_brief` 恰好四个键，且物理上不可能塞进 `executor_claims`：它只从 plan/stage_runtime
  读，函数体内没有任何对 `executor_claims` 的引用（有单测断言键集合）。

P1 只实现"写"这一侧：audit_brief 不被任何节点使用（P2 审核子图才接）。
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from .state import ProjectState, max_stages_limit

AUDIT_BRIEF_KEYS = ("baseline_paths", "target_dir", "step_checklist", "project_type")

# 真模型必须照这个形状回 JSON（P1.6）；键名与 state 字段一一对应，解析失败重试一次就停
OUTPUT_SCHEMA_REQUIREMENT = {
    "type": "object",
    "required": ["items", "ambiguities"],
    "items": {
        "type": "array",
        "min_items": 1,
        "item": {"key": "str", "value": "str", "source": "用户决策|客户需求", "explicit": "bool"},
    },
    "ambiguities": {
        "type": "array",
        "item": {"item": "str", "why": "str", "options": ["str"]},
    },
    "note": "若需求文本已明确口径且没有真歧义，ambiguities 返回空数组 []，不要为凑项硬编歧义。",
}

OUTPUT_SCHEMA_PLAN = {
    "type": "object",
    "required": ["stages"],
    "stages": {
        "type": "array",
        "min_items": 1,
        "max_items": 8,
        "item": {
            "stage_id": "str，形如 stage1（只允许小写字母数字下划线短横）",
            "name": "str",
            "baseline_refs": "array[str]，必须从 available_refs 里原样挑",
            "script_paths": "array[str]，只读试跑阶段一律给空数组（不跑流程脚本）",
            "expected_artifacts": 'array[str]，只读试跑固定写 ["reports/<stage_id>.md"]，且 stage_id 替换为本阶段 id',
            "checklist": "array[str]，非空",
        },
    },
}


def render(view: dict[str, Any]) -> str:
    """把视图渲染成给模型看的文本：键排序 + 紧凑 JSON，保证字节稳定。"""
    return json.dumps(view, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _inputs(project_root: str) -> list[str]:
    """项目 inputs/ 下的相对路径清单（排序后取前 40 个，避免超长）。"""
    root = Path(project_root) / "inputs"
    if not root.is_dir():
        return []
    paths = sorted(
        str(path.relative_to(project_root)).replace("\\", "/")
        for path in root.rglob("*")
        if path.is_file()
    )
    return paths[:40]


def _input_excerpts(
    project_root: str, *, max_files: int = 5, per_chars: int = 4000, total_chars: int = 12000
) -> list[dict]:
    """只读 inputs/ 下少量小文本片段，防大文件把上下文撑爆；只放相对路径。"""
    root = Path(project_root) / "inputs"
    out: list[dict] = []
    if not root.is_dir():
        return out
    used = 0
    allowed = {".md", ".txt", ".csv", ".tsv", ".json"}
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        if len(out) >= max_files or used >= total_chars:
            break
        if path.suffix.lower() not in allowed or path.stat().st_size > 65536:
            continue
        rel = str(path.relative_to(Path(project_root))).replace("\\", "/")
        text = path.read_text(encoding="utf-8", errors="replace")[:per_chars]
        room = max(0, total_chars - used)
        text = text[:room]
        used += len(text)
        out.append({"path": rel, "excerpt": text})
    return out


def _pilot_root_inputs(root_str: str) -> list[str]:
    """试点目录根下的输入文件（不含框架目录与结果目录）。"""
    root = Path(root_str)
    if not root.is_dir():
        return []
    out: list[str] = []
    for item in sorted(root.iterdir(), key=lambda p: p.name):
        name = item.name
        if name in ("reports", "supervisor", "workspace", ".git") or name.startswith("3.数据结果_"):
            continue
        if name.endswith("_snapshot.R") or name.endswith(".log") or name.endswith(".out"):
            continue
        if item.is_file():
            out.append(name)
    return out[:40]


def _pilot_root_excerpts(root_str: str) -> list[dict]:
    root = Path(root_str)
    out: list[dict] = []
    used = 0
    total_chars = 20000
    for path in sorted(root.glob("*")) if root.is_dir() else []:
        if len(out) >= 8 or used >= total_chars or not path.is_file():
            continue
        suffix = path.suffix.lower()
        if suffix in (".txt", ".md") and path.stat().st_size <= 65536:
            text = path.read_text(encoding="utf-8", errors="replace")[:5000]
            out.append({"path": path.name, "excerpt": text})
            used += len(text)
        elif suffix == ".xlsx" and len([x for x in out if x.get("kind") == "xlsx_summary"]) < 2:
            try:
                import openpyxl  # type: ignore
            except ImportError:
                continue
            try:
                wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
                parts: list[str] = []
                for ws in wb.worksheets[:2]:
                    parts.append(f"[sheet {ws.title}]")
                    for r_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
                        if r_idx > 40:
                            break
                        vals = [str(c).strip() for c in row if c is not None and str(c).strip()]
                        if vals:
                            parts.append(f"第{r_idx}行: " + " | ".join(vals)[:300])
                wb.close()
                text = "\n".join(parts)[:7000]
                out.append({"path": path.name, "kind": "xlsx_summary", "excerpt": text})
                used += len(text)
            except Exception:
                continue
    return out


def _pilot_line_check_baseline_paths(pilot: Any) -> list[str]:
    paths = [f"{pilot.out_root}/QC/MouseQC.xls", f"{pilot.out_root}/QC/MouseQC_Methylation.xls"]
    for case, control in pilot.comparisons:
        base = f"{pilot.out_root}/{case}_vs_{control}"
        paths.extend([f"{base}/DMP/DMPs.xls", f"{base}/DMR/DMRs.xls"])
    paths.append("sample_info.txt")
    return paths[:12]


def requirement_view(state: ProjectState, pilot: Any = None) -> dict[str, Any]:
    project = state.get("project") or {}
    root_str = project.get("root", "")
    if pilot is not None:
        return {
            "project_name": project.get("name", ""),
            "project_type": project.get("type", ""),
            "inputs": _pilot_root_inputs(root_str),
            "input_excerpts": _pilot_root_excerpts(root_str),
            "output_schema": OUTPUT_SCHEMA_REQUIREMENT,
            "layout_note": (
                "本试点输入直接放在项目根目录（如 rawdata/ 软链接、xlsx、txt），可能没有 inputs/ 目录；"
                "客户比较要求以 input_excerpts 中 xlsx 的比较表行为准，分组名称以分组信息列为准。"
            ),
        }
    return {
        "project_name": project.get("name", ""),
        "project_type": project.get("type", ""),
        "inputs": _inputs(project.get("root", "")),
        "input_excerpts": _input_excerpts(project.get("root", "")),
        "output_schema": OUTPUT_SCHEMA_REQUIREMENT,
    }


def plan_view(state: ProjectState, refs: list[str] | None = None, pilot: Any = None) -> dict[str, Any]:
    from ..policy import pilot as pilot_mod

    requirement = state.get("requirement") or {}
    project = state.get("project") or {}
    available = list(refs or []) or _inputs(project.get("root", ""))
    limit = max_stages_limit()
    schema = copy.deepcopy(OUTPUT_SCHEMA_PLAN)
    schema["stages"]["max_items"] = limit
    if pilot is not None:
        summary = pilot_mod.pilot_view_summary(pilot)
        available = _pilot_root_inputs(project.get("root", ""))
        schema["stages"]["item"]["script_paths"] = f"array[str]，填 [{summary['source_script']}]（框架也会统一钉死）"
        schema["stages"]["item"]["expected_artifacts"] = "array[str]，填 pilot.expected_pipeline_files 加 reports/<stage_id>.md"
        return {
            "project_name": project.get("name", ""),
            "project_type": project.get("type", ""),
            "inputs": available,
            "available_refs": available,
            "requirement_items": requirement.get("items", []),
            "ambiguities": requirement.get("ambiguities", []),
            "max_stages": limit,
            "max_rework": 2,
            "output_schema": schema,
            "pilot": summary,
            "planning_guidance": (
                "mm285k.R 一次跑完 QC 与全部配对比较，不要拆成重复运行流程的多个阶段：规划 1 个执行阶段（stage1）即可。"
                "参数（project_id/comparisons/Rscript 路径）以本视图 pilot 为准，阶段检查单写清要核对的关键产物与分组。"
            ),
        }
    return {
        "project_name": project.get("name", ""),
        "project_type": project.get("type", ""),
        "inputs": available,
        "available_refs": available,
        "requirement_items": requirement.get("items", []),
        "ambiguities": requirement.get("ambiguities", []),
        "max_stages": limit,
        "max_rework": 2,
        "output_schema": schema,
    }


def executor_view(state: ProjectState, pilot: Any = None) -> dict[str, Any]:
    from ..policy import pilot as pilot_mod

    plan = state.get("plan") or {}
    stages = plan.get("stages") or []
    cursor = int(plan.get("cursor", 0))
    stage = stages[cursor] if 0 <= cursor < len(stages) else {}
    runtime = state.get("stage_runtime") or {}
    checks = state.get("handoff_checks") or []
    prior_missing = checks[-1]["missing"] if checks and not checks[-1]["ok"] else []
    rework = state.get("rework") or {}
    same_stage = str(rework.get("stage_id", "")) == str(runtime.get("stage_id", ""))
    base = {
        "stage_id": runtime.get("stage_id", stage.get("stage_id", "")),
        "round": runtime.get("round", 1),
        "target_dir": "reports/",
        "baseline_refs": stage.get("baseline_refs", []),
        "script_paths": stage.get("script_paths", []),
        "expected_artifacts": stage.get("expected_artifacts", []),
        "checklist": stage.get("checklist", []),
        "prior_missing": prior_missing,
        "execution_rules": [
            "只用只读命令核对本阶段 baseline_refs / checklist；禁止自写或修改流程脚本。",
            "先读 baseline_refs 拿数值、对照 checklist 得出结论后即可写报告；不要反复 fs.list / ls 同一批目录。",
            "结束前必须调用一次 reports.write 写当前阶段报告正文（路径由框架生成），否则交接对账判失败。",
            "shell.run 不许管道 |、重定向 > 或串联；比较符字符串里也不要写 >。若被拒，改用 fs.read 读到的内容核对，并继续调用 reports.write 写报告。",
        ],
        # P2：审核打回后的返工范围（严格等于该轮 findings；没有返工就是空清单）
        "rework_scope": list(rework.get("scope") or []) if same_stage else [],
    }
    if pilot is not None:
        summary = pilot_mod.pilot_view_summary(pilot)
        project_root = str((state.get("project") or {}).get("root", "") or "")
        summary["sample_rows_from_client_xlsx"] = pilot_mod.sample_rows_from_xlsx(project_root)
        base["target_dir"] = summary["out_root"] + "/"
        base["pilot"] = summary
        sbatch_rel = "workspace/shell/s12_mm285k.sbatch.sh"
        sbatch_template = (
            "#!/usr/bin/env bash\n"
            "#SBATCH --partition=long\n"
            "#SBATCH --job-name=mm285k_lg_s12\n"
            "#SBATCH --cpus-per-task=8\n"
            "#SBATCH --mem=32G\n"
            "#SBATCH --time=04:00:00\n"
            "#SBATCH --output=slurm-%j.out\n"
            "#SBATCH --error=slurm-%j.err\n"
            "set -eo pipefail\n"
            f"cd {project_root}\n"
            f"{summary['rscript']} {summary['snapshot_relpath']}\n"
        )
        summary["sbatch_script_rel"] = sbatch_rel
        summary["sbatch_content_template"] = sbatch_template
        base["execution_rules"] = [
            "M3 真实流程试点：按下面固定步骤直接调用工具推进，少做重复目录探查；不要在思考里反复推演，直接发工具调用。",
            "硬性工具边界：shell.run 只用于只读查看（ls/cat/head/tail/wc/grep），不支持 mkdir、rm、sbatch、Rscript --version 或重定向/管道；workspace.write 会自动创建父目录（含 workspace/shell/），绝对不需要 mkdir；写报告用 reports.write 且只传 content（不要传 path）。",
            f"第 1 步（样本表，已完成则幂等跳过）：调用 workspace.write，参数 path=\"sample_info.txt\"，content 的表头为 SentrixBarcode_A<TAB>SentrixPosition_A<TAB>Sample_Name<TAB>Sample_Group，12 行直接按 pilot.sample_rows_from_client_xlsx 逐行拼 tab（也可先用 read 核对现有文件已正确）。",
            f"第 2 步（快照，已完成会幂等复用）：调用 pipeline.snapshot，参数为 {{}}，生成 {summary['snapshot_relpath']}（project_id={summary['project_id']}，比较组已钉死）。",
            f"第 3 步（写投递脚本）：调用 workspace.write，参数 path=\"{sbatch_rel}\"，content 原样使用本视图 pilot.sbatch_content_template 字符串（已通过载体校验，不要改动 Rscript 路径或脚本名）。",
            f"第 4 步（投递作业）：调用 job.submit，参数为 {{\"script\": \"{sbatch_rel}\"}}；从返回文本或 data.job.job_id 拿到 job_id（框架已做 marker 与同名 job-name 查重，不会重复投递）。不要自己调 sbatch 命令。",
            "第 5 步（等完工）：调用 job.wait，参数为 {\"job_id\": \"第4步拿到的job_id\"}。它会一直等到 SLURM 终态（正常约 30~40 分钟），返回 COMPLETED 且 exit_code=0 后才进入下一步；若仍在跑或返回超时提示，再次调用 job.wait 等同一个 job_id，绝不要重复 job.submit 换名重投。",
            f"第 6 步（抽查行数，最多 2~3 次 shell.run 就够）：作业 COMPLETED 后，只抽查 2~3 个关键文件行数（例如执行 wc -l {summary['out_root']}/T5224_vs_Young/DMP/DMPs.xls 再执行 wc -l {summary['out_root']}/Ctrl_vs_Young/DMR/DMRs.xls）。严禁逐个文件查 15 次行数，严禁用 grep/sed/cat 去审计 slurm-*.out 或 slurm-*.err 日志（日志与全部行数硬核对由框架交接和独立审核负责，你查得再多也不替代审核）。",
            "第 7 步（写报告收尾）：必须调用一次 reports.write，只传 content（正文写清 job_id、project_id、三组比较、交付目录与核对到的关键文件行数）；写完报告且无后续工具调用即结束本轮执行。",
            "rawdata/ 是指向原项目的软链接：绝对禁止删除、移动、改名、覆盖 rawdata/ 下任何文件。",
        ]
    return base


def _stage_rows(state: ProjectState) -> list[dict[str, Any]]:
    """每个阶段按**它自己的**审核台账与交接记录填状态。

    原来的写法只读 `stage_runtime`（只存最后/当前一个阶段），多阶段时会拿最后阶段的
    状态去填所有阶段——m0-07 的报告里 stage1 就因此被误标。这里改成逐阶段取记录。
    """
    plan = state.get("plan") or {}
    runtime = state.get("stage_runtime") or {}
    checks = state.get("handoff_checks") or []
    runs = state.get("audit_runs") or []
    rows: list[dict[str, Any]] = []
    for stage in plan.get("stages") or []:
        stage_id = stage.get("stage_id", "")
        stage_runs = [item for item in runs if str(item.get("stage_id")) == stage_id]
        latest = next((item for item in reversed(checks) if item.get("stage_id") == stage_id), None)
        audited = any(
            item.get("family") == "step" and str(item.get("verdict")) in ("通过", "偏差")
            for item in stage_runs
        )
        if stage_id == runtime.get("stage_id"):
            status, round_no = str(runtime.get("status", "")), int(runtime.get("round", 0) or 0)
        elif latest and latest.get("ok"):
            status, round_no = ("audited" if audited else "done"), int(latest.get("round", 0) or 0)
        else:
            status, round_no = "pending", 0
        rows.append({
            "stage_id": stage_id,
            "name": stage.get("name", ""),
            "status": status,
            "round": round_no,
            "last_verdict": str(stage_runs[-1].get("verdict", "")) if stage_runs else "",
        })
    return rows


def report_view(state: ProjectState, pending_questions: list[str] | None = None) -> dict[str, Any]:
    """收工报告节点的最小视图：计划摘要 + 审核结论 + 产物清单 + 待确认项 + 报告骨架。

    只给"写小结"用，故意不带命令明细、需求全文与手册正文（P1.6 超时教训）。
    """
    project = state.get("project") or {}
    runs = state.get("audit_runs") or []
    final_runs = [item for item in runs if str(item.get("family")) == "final"]
    final_audit = state.get("final_audit") or {}
    return {
        "project_name": project.get("name", ""),
        "project_type": project.get("type", ""),
        "plan_summary": _stage_rows(state),
        "final_verdict": str(final_audit.get("verdict", "") or (final_runs[-1].get("verdict", "") if final_runs else "")),
        "final_audit_report": str(final_runs[-1].get("report_path", "")) if final_runs else "",
        "audit_rounds": [
            {
                "family": str(item.get("family", "")),
                "stage_id": str(item.get("stage_id", "")),
                "round": int(item.get("round", 0) or 0),
                "verdict": str(item.get("verdict", "")),
            }
            for item in runs
        ],
        "artifact_paths": [item["path"] for item in (state.get("artifacts") or [])],
        "pending_questions": list(pending_questions or []),
        "report_skeleton": ["小结", "阶段", "产物", "执行过的命令", "需求口径", "待用户确认"],
        "jobs": state.get("jobs") or [],
        "summary_rules": (
            [
                "终审结论与逐步审核结论已在本视图中（final_verdict / audit_rounds），直接据实陈述，不要再复述审核过程。",
                "只输出约 300 字的正式小结正文（连续段落，不要标题、不要表格、不要 YAML）。",
                "禁止输出思考过程、禁止调用或伪造任何工具。",
                "本次试点真实执行了 jobs 中列出的 SLURM 作业与管线快照脚本；请按 jobs 实际状态与交付文件据实陈述。",
            ]
            if state.get("jobs")
            else [
                "终审结论与逐步审核结论已在本视图中（final_verdict / audit_rounds），直接据实陈述，不要再复述审核过程。",
                "只输出约 300 字的正式小结正文（连续段落，不要标题、不要表格、不要 YAML）。",
                "禁止输出思考过程、禁止调用或伪造任何工具（不要写 TaskCreate、tool_call、<tool_call>、代码围栏里的调用示例）。",
                "视图未提供管线脚本执行明细；不要声称“按派活简报中的管线脚本路径运行”或虚构脚本执行。",
            ]
        ),
    }


def audit_brief(state: ProjectState, pilot: Any = None) -> dict[str, Any]:
    """审核子图的唯一输入：恰好四个键，不含 claims、不含执行体自述。"""
    plan = state.get("plan") or {}
    stages = plan.get("stages") or []
    cursor = int(plan.get("cursor", 0))
    stage = stages[cursor] if 0 <= cursor < len(stages) else {}
    project = state.get("project") or {}
    if pilot is not None:
        checklist = [str(x)[:180] for x in (stage.get("checklist") or [])][:16]
        if not checklist:
            checklist = ["核对 QC 与各比较组 DMP/DMR 关键文件非空且行数符合预期"]
        return {
            "baseline_paths": _pilot_line_check_baseline_paths(pilot),
            "target_dir": pilot.out_root + "/",
            "step_checklist": checklist,
            "project_type": project.get("type", ""),
        }
    return {
        "baseline_paths": list(stage.get("baseline_refs", [])),
        "target_dir": "reports/",
        "step_checklist": list(stage.get("checklist", [])),
        "project_type": project.get("type", ""),
    }


def final_brief(state: ProjectState, pilot: Any = None) -> dict[str, Any]:
    """终审用的简报：同样恰好四键，取"最后一个阶段"的基线/检查单。

    终审发生在游标已经走完所有阶段之后，`audit_brief` 这时候取不到阶段，所以单独给一个。
    """
    plan = state.get("plan") or {}
    stages = plan.get("stages") or []
    stage = stages[-1] if stages else {}
    project = state.get("project") or {}
    if pilot is not None:
        checklist: list[str] = []
        for item in stages:
            for rule in item.get("checklist") or []:
                text = str(rule)[:180]
                if text not in checklist:
                    checklist.append(text)
        if not checklist:
            checklist = ["核对全部期望交付文件非空、基线行数相符"]
        return {
            "baseline_paths": _pilot_line_check_baseline_paths(pilot),
            "target_dir": pilot.out_root + "/",
            "step_checklist": checklist[:16],
            "project_type": project.get("type", ""),
        }
    return {
        "baseline_paths": list(stage.get("baseline_refs", [])),
        "target_dir": "deliverable/",
        "step_checklist": list(stage.get("checklist", [])),
        "project_type": project.get("type", ""),
    }


# --------------------------------------------------------------------------- 审核子图视图（P2）
#
# 审核子图的节点不直接见主 state：函数入参全是显式值，拼出来的视图只含简报、证据与差异，
# 物理上没有任何"执行体自述"的位置（伪造也塞不进去）。


def audit_inspect_view(
    brief: dict[str, Any],
    *,
    evidence: list[str],
    blocked_reads: list[str],
    turns_left: int,
) -> dict[str, Any]:
    """取证轮视图：给审核员看"派发四样 + 已经取到的证据 + 读被拒的记录"。"""
    return {
        "brief": brief,
        "evidence_so_far": list(evidence)[:12],
        "blocked_reads": list(blocked_reads)[:6],
        "turns_left": int(turns_left),
        "rules": [
            "只按 step_checklist 逐条取证；每取一条都要留下路径。",
            "reports/ 下除工作报告外禁读；supervisor/ 与 workspace/ 禁读。",
            "凡需实测数字的核对项（行数、取值、阈值比较），可用 shell.run 执行 wc -l/head/cat 等只读命令实测，"
            "或用 fs.read 取出 inputs/ 文件正文核对；只凭 fs.stat 的 size/sha256 不算取证，不能据此下结论。",
            "`evidence_so_far` 只是**摘要索引**（只有 size/sha256）；正文与命令输出在随后的 tool 消息里"
            "（如「工具 fs.read 结果」对应的 tool 消息），已经在 tool 消息里给出的内容不要说成没取到。",
            "阶段报告等产物是否存在由框架确定性对账，不需要你判断；不要写“文件未落盘”这类未取证结论，"
            "也不许把没有真正执行过的命令写进 evidence。",
        ],
    }


AUDIT_OUTPUT_SCHEMA = {
    "type": "object",
    "required": ["verdict", "findings", "evidence"],
    "verdict": "通过|偏差|打回|升级",
    "findings": "array[str]，每条 <=200 字、能定位到文件或检查单条目；打回时必须非空",
    "evidence": "array[str]，形如 '<路径> → <命令输出摘要>'，不许为空",
}


def audit_verdict_view(
    brief: dict[str, Any],
    *,
    evidence: list[str],
    blocked_reads: list[str],
    diff: dict[str, Any] | None = None,
    receipt: dict[str, bool] | None = None,
) -> dict[str, Any]:
    """结论轮视图：证据 + （终审多给）清单差异与回执核对 + 输出格式。"""
    view: dict[str, Any] = {
        "brief": brief,
        "evidence": list(evidence)[:24],
        "blocked_reads": list(blocked_reads)[:8],
        "output_schema": AUDIT_OUTPUT_SCHEMA,
    }
    if diff is not None:
        view["deliverable_diff"] = {
            key: list(diff.get(key) or [])[:12]
            for key in ("missing", "extra", "empty", "unreadable", "notes")
        }
        if diff.get("mismatch"):
            view["deliverable_diff"]["mismatch"] = list(diff.get("mismatch") or [])[:12]
    if receipt is not None:
        view["receipt_check"] = dict(receipt)
    return view

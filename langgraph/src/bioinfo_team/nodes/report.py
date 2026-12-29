"""write_report / mark_blocked：收工报告与阻断报告。

两条硬要求（对应验收 B1 / B5）：
- 正常收工：`reports/工作报告.md`，标题含"已完成"，不含"未完成"；
- 被阻断：`reports/工作报告-未完成.md`，标题含"未完成"，**全文不出现"已完成"**，
  否则读报告的人会误判成干完了。

两份报告的骨架（阶段表、产物表、命令表）都由框架从 state 渲染，模型只贡献一段小结，
所以"报告里写了什么"永远可追溯：数字来自 state，小结来自 model_calls 里登记的哈希。
"""

from __future__ import annotations

from typing import Any

from ..models.base import ModelRaised
from ..policy import paths as path_policy
from ..runtime.state import blocked_reasons, pending_questions
from ..tools import reports
from . import model_turn

STATUS_CN = {"done": "通过", "running": "进行中", "blocked": "阻断", "rework": "回炉"}


def _status_table(state: dict[str, Any]) -> list[str]:
    plan = state.get("plan") or {}
    runtime = state.get("stage_runtime") or {}
    current = str(runtime.get("stage_id", ""))
    lines = ["| 阶段 | 名称 | 轮次 | 状态 |", "| --- | --- | --- | --- |"]
    for stage in plan.get("stages", []):
        stage_id = stage.get("stage_id", "")
        if stage_id == current:
            status = STATUS_CN.get(str(runtime.get("status", "")), "未开始")
            round_no = runtime.get("round", 1)
        else:
            done = any(
                check.get("stage_id") == stage_id and check.get("ok")
                for check in (state.get("handoff_checks") or [])
            )
            status = STATUS_CN["done"] if done else "未开始"
            round_no = 1
        lines.append(f"| {stage_id} | {stage.get('name', '')} | {round_no} | {status} |")
    return lines


def _artifact_table(state: dict[str, Any]) -> list[str]:
    artifacts = state.get("artifacts") or []
    lines = ["| 文件 | 大小 | sha256 | 产出者 |", "| --- | --- | --- | --- |"]
    for item in artifacts:
        lines.append(
            f"| {item['path']} | {item['size']} | {item['sha256'][:16]}… | {item['produced_by']} |"
        )
    if not artifacts:
        lines.append("| （无） | - | - | - |")
    return lines


def _command_table(state: dict[str, Any]) -> list[str]:
    entries = state.get("shell_log") or []
    lines = ["| 命令 | 退出码 | 输出去向 |", "| --- | --- | --- |"]
    for entry in entries:
        where = entry.get("stdout_path") or "（内联）"
        lines.append(f"| `{entry['cmd']}` | {entry['exit_code']} | {where} |")
    if not entries:
        lines.append("| （无） | - | - |")
    return lines


def _requirement_summary(state: dict[str, Any]) -> list[str]:
    requirement = state.get("requirement") or {}
    lines = ["| 口径 | 取值 | 来源 |", "| --- | --- | --- |"]
    for item in requirement.get("items", []):
        lines.append(f"| {item['key']} | {item['value']} | {item['source']} |")
    if not requirement.get("items"):
        lines.append("| （无） | - | - |")
    return lines


def write_report(state: dict[str, Any], ctx: Any) -> dict[str, Any]:
    runtime = state.get("stage_runtime") or {}
    if runtime.get("status") == "blocked":
        return mark_blocked(state, ctx)

    project = state.get("project") or {}
    view = {
        "project_name": project.get("name", ""),
        "project_type": project.get("type", ""),
        "requirement_items": (state.get("requirement") or {}).get("items", []),
        "stages": [
            {"stage_id": item.get("stage_id", ""), "name": item.get("name", "")}
            for item in (state.get("plan") or {}).get("stages", [])
        ],
        "artifact_paths": [item["path"] for item in (state.get("artifacts") or [])],
        "pending_questions": pending_questions(state),
    }
    response, call = model_turn(ctx, node="write_report", slot="supervisor", view=view)
    if response.raise_kind:
        raise ModelRaised(response.raise_kind, response.raise_detail)

    lines = [
        "# 工作报告：已完成",
        "",
        f"- 项目：{project.get('name', '')}（{project.get('type', '')}）",
        f"- 运行模式：{(state.get('run') or {}).get('mode', '')}｜provider：{(state.get('run') or {}).get('provider', '')}",
        "",
        "## 小结",
        "",
        response.text.strip() or "（模型没给小结）",
        "",
        "## 阶段",
        "",
        *_status_table(state),
        "",
        "## 产物",
        "",
        *_artifact_table(state),
        "",
        "## 执行过的命令",
        "",
        *_command_table(state),
        "",
        "## 需求口径",
        "",
        *_requirement_summary(state),
        "",
        "## 待用户确认",
        "",
    ]
    pending = pending_questions(state)
    if pending:
        lines.extend(f"- {item}" for item in pending)
    else:
        lines.append("（无）")

    rel_path = path_policy.REPORT_DONE
    artifact, _skipped = reports.write_text(
        ctx.project_root,
        rel_path,
        "\n".join(lines) + "\n",
        produced_by="write_report",
        kind="报告",
        force=ctx.force,
    )
    return {
        "artifacts": [artifact],
        "model_calls": [call],
        "report_paths": {**(state.get("report_paths") or {}), "工作报告": rel_path},
    }


def mark_blocked(state: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """阻断收工：只写 `工作报告-未完成.md`，绝不写"已完成"那份。"""
    project = state.get("project") or {}
    runtime = state.get("stage_runtime") or {}
    reasons = blocked_reasons(state)
    if not reasons:
        reasons = list(runtime.get("blockers") or []) or ["未给出具体阻断原因（实现缺陷）"]

    lines = [
        "# 工作报告：未完成（流程阻断）",
        "",
        f"- 项目：{project.get('name', '')}（{project.get('type', '')}）",
        f"- 阻断位置：{runtime.get('stage_id') or '计划阶段'}｜轮次：{runtime.get('round', 0)}",
        "",
        "## 阻断原因",
        "",
    ]
    lines.extend(f"- {item}" for item in reasons)
    lines.extend(
        [
            "",
            "## 阶段",
            "",
            *_status_table(state),
            "",
            "## 已经落地的文件（不代表验收通过）",
            "",
            *_artifact_table(state),
            "",
            "## 下一步",
            "",
            "1. 按上面的阻断原因补齐输入或脚本；",
            "2. 用 `bioinfo-team resume --project <项目名>` 从存档继续，不要从头重跑；",
            "3. 若报告内容需要覆盖，确认后加 `--force`。",
        ]
    )

    rel_path = path_policy.blocked_report_path()
    artifact, _skipped = reports.write_text(
        ctx.project_root,
        rel_path,
        "\n".join(lines) + "\n",
        produced_by="mark_blocked",
        kind="报告",
        force=ctx.force,
    )
    return {
        "artifacts": [artifact],
        "report_paths": {**(state.get("report_paths") or {}), "工作报告": rel_path},
    }

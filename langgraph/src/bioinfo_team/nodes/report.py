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

from datetime import datetime

from ..models.base import ModelRaised
from ..policy import paths as path_policy
from ..runtime import projection
from ..runtime.state import blocked_reasons, pending_questions, resolve_model_blockers
from ..tools import reports
from . import model_turn

# 小结答复上限：推理模型的思考 token 也吃这个额度；实测 4000 被吃满，8000 在 m0-07 仍被吃满（正文 0 字），提到 16000
REPORT_MAX_TOKENS = 16000
# 兜底错误码：模型没给正文 / 正文被长度截断
EMPTY_SUMMARY_CODE = "model:empty_summary"
LENGTH_SUMMARY_CODE = "model:length_truncated"

STATUS_CN = {
    "done": "通过",
    "running": "进行中",
    "audited": "已审",
    "blocked": "阻断",
    "rework": "回炉",
}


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


def _audit_summary(state: dict[str, Any]) -> list[str]:
    """审核台账：每轮一条（family / 阶段 / 轮次 / 结论 / 报告路径）。"""
    runs = state.get("audit_runs") or []
    lines = ["| 审核 | 阶段 | 轮次 | 结论 | 报告 |", "| --- | --- | --- | --- | --- |"]
    for item in runs:
        family = "逐步审核" if str(item.get("family")) == "step" else "终审"
        lines.append(
            f"| {family} | {item.get('stage_id', '')} | {item.get('round', '')} | "
            f"{item.get('verdict', '')} | {item.get('report_path', '')} |"
        )
    if not runs:
        lines.append("| （无） | - | - | - | - |")
    return lines


def _deviation_section(state: dict[str, Any]) -> list[str]:
    """偏差条目：state 不存自由文本，所以这里给"哪一轮、看哪份报告"，条目本身在报告 findings 节。"""
    lines: list[str] = []
    for item in state.get("audit_runs") or []:
        if str(item.get("verdict")) != "偏差":
            continue
        family = "逐步审核" if str(item.get("family")) == "step" else "终审"
        lines.append(
            f"- {family}｜{item.get('stage_id', '')}｜第 {item.get('round', '')} 轮："
            f"偏差条目见 {item.get('report_path', '')} 的 findings 节"
        )
    if not lines:
        lines.append("（无偏差）")
    return lines


def write_report(state: dict[str, Any], ctx: Any) -> dict[str, Any]:
    runtime = state.get("stage_runtime") or {}
    if runtime.get("status") == "blocked":
        return mark_blocked(state, ctx)

    project = state.get("project") or {}
    view = projection.report_view(state, pending_questions(state))
    response, call = model_turn(
        ctx,
        node="write_report",
        slot="supervisor",
        view=view,
        brief="report",
        max_tokens=REPORT_MAX_TOKENS,
    )
    if response.raise_kind:
        raise ModelRaised(response.raise_kind, response.raise_detail)

    summary = (response.text or "").strip()
    fallback_code = summary_fallback_code(response.text, response.finish_reason)
    if fallback_code:
        # 模型没给出可用正文：用 state 里的数字生成结构化摘要，并在报告里标明来源与错误码
        summary = _framework_summary(state)
        summary_source = f"框架生成摘要（模型未返回正文）｜错误码：{fallback_code}"
    else:
        summary_source = "模型"

    lines = [
        "# 工作报告：已完成",
        "",
        f"- 项目：{project.get('name', '')}（{project.get('type', '')}）",
        f"- 运行模式：{(state.get('run') or {}).get('mode', '')}｜provider：{(state.get('run') or {}).get('provider', '')}",
        f"- 小结来源：{summary_source}",
        "",
        "## 小结",
        "",
        summary,
        "",
        "## 阶段",
        "",
        *_status_table(state),
        "",
        "## 审核",
        "",
        *_audit_summary(state),
        "",
        "## 偏差",
        "",
        *_deviation_section(state),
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

    rel_path = path_policy.done_report_path(int(getattr(ctx, "run_no", 1) or 1))
    artifact, _skipped = reports.write_text(
        ctx.project_root,
        rel_path,
        "\n".join(lines) + "\n",
        produced_by="write_report",
        kind="报告",
        force=ctx.force,
    )
    if fallback_code:
        return {
            "artifacts": [artifact],
            "model_calls": [call],
            "report_paths": {**(state.get("report_paths") or {}), "工作报告": rel_path},
            # 兜底时留痕：退出码按真实情况算 1，不伪装成模型写完
            "blockers": [fallback_code],
        }

    # 模型写成功：把同节点以前残留的兜底 blocker 标为 resolved（保留历史，不删除）
    now = (state.get("run") or {}).get("fake_now") or datetime.now().isoformat(timespec="seconds")
    active, history = resolve_model_blockers(state, now, "后续 write_report 成功覆盖")
    return {
        "artifacts": [artifact],
        "model_calls": [call],
        "report_paths": {**(state.get("report_paths") or {}), "工作报告": rel_path},
        "blockers": active,
        "blocker_history": history,
    }


def summary_fallback_code(text: str, finish_reason: str) -> str:
    """判断小结要不要走框架兜底：空正文 → empty_summary；长度截断 → length_truncated。"""
    if not (text or "").strip():
        return EMPTY_SUMMARY_CODE
    if (finish_reason or "") == "length":
        return LENGTH_SUMMARY_CODE
    return ""


def _framework_summary(state: dict[str, Any]) -> str:
    """用 state 里的数字拼一段结构化摘要（不编内容，只汇总已有事实）。"""
    plan = state.get("plan") or {}
    stages = plan.get("stages") or []
    artifacts = state.get("artifacts") or []
    logs = state.get("shell_log") or []
    bad = [item for item in logs if item.get("exit_code") != 0]
    pending = pending_questions(state)
    finished = sum(1 for item in stages if item.get("stage_id"))
    lines = [
        f"- 阶段：共 {finished} 段，游标 {plan.get('cursor', 0)}/{finished}；"
        f"阶段清单：{'、'.join(str(s.get('stage_id', '')) for s in stages) or '（无）'}",
        f"- 产物：{len(artifacts)} 份；路径见下方「产物」表",
        f"- 只读命令：{len(logs)} 条，非零退出 {len(bad)} 条",
        f"- 待用户确认：{len(pending)} 条；清单见下方「待用户确认」",
        "- 说明：本段摘要由框架从运行状态汇总，模型本次未返回可用正文。",
    ]
    return "\n".join(lines)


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

    rel_path = path_policy.blocked_report_path(int(getattr(ctx, "run_no", 1) or 1))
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

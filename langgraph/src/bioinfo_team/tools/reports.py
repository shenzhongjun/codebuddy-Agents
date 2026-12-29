"""报告与文档落盘（框架侧唯一写入口）。

铁律 4：路径由框架按"种类 + stage_id"生成，模型只给正文，不能指定路径；
同名同哈希跳过（幂等，续跑/回炉不重复），同名不同哈希要求 `--force`。
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from ..policy import paths as path_policy
from .registry import ToolResult, ToolSpec


class ReportConflict(RuntimeError):
    """同名报告内容不同，需要 --force 才覆盖。"""


def write_text(
    root: str | Path,
    rel_path: str,
    content: str,
    *,
    produced_by: str,
    kind: str,
    force: bool = False,
) -> tuple[dict[str, Any], bool]:
    """写一份文件并返回 (artifact, 是否跳过)。跳过 = 已存在且哈希相同。"""
    target = path_policy.resolve_write(root, rel_path)
    payload = content.encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()
    if target.exists():
        existing = hashlib.sha256(target.read_bytes()).hexdigest()
        if existing == digest:
            return {
                "path": rel_path,
                "sha256": digest,
                "size": len(payload),
                "produced_by": produced_by,
                "kind": kind,
            }, True
        if not force:
            raise ReportConflict(
                f"{rel_path} 已存在且内容不同（旧 {existing[:12]}… 新 {digest[:12]}…）；"
                f"确认要覆盖请加 --force"
            )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)
    return {
        "path": rel_path,
        "sha256": digest,
        "size": len(payload),
        "produced_by": produced_by,
        "kind": kind,
    }, False


def _write_tool(args: dict[str, Any], ctx: Any, profile: dict[str, Any]) -> ToolResult:
    rel_path = path_policy.stage_report_path(
        ctx.current_stage,
        int(getattr(ctx, "current_round", 1) or 1),
        int(getattr(ctx, "run_no", 1) or 1),
    )
    content = str(args.get("content", ""))
    if not content.strip():
        return ToolResult(False, error="报告正文为空", rule="empty_content")
    try:
        artifact, skipped = write_text(
            ctx.project_root,
            rel_path,
            content,
            produced_by="executor",
            kind="报告",
            force=bool(ctx.force),
        )
    except path_policy.JailError as exc:
        return ToolResult(False, error=str(exc), rule="write_jail")
    except ReportConflict as exc:
        return ToolResult(False, error=str(exc), rule="report_conflict")
    state_text = "已存在同内容，跳过" if skipped else "已写入"
    return ToolResult(
        True,
        text=f"{rel_path}（{state_text}，sha256={artifact['sha256'][:12]}…）",
        data={"artifact": artifact, "skipped": skipped},
    )


SPECS = (
    ToolSpec("reports.write", "写当前阶段报告（路径由框架生成，只给正文）", {"content": "报告正文 Markdown"}, _write_tool),
)

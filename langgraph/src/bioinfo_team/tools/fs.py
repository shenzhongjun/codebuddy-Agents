"""只读文件工具：list / stat / read。

读范围由档案决定：
- `read_scope = "project"`：只能读项目根以内；
- `read_scope = "all"`（主管）：可读全盘，但凭据类路径硬拒（secrets / .ssh / id_rsa）。
无论哪档都不提供写操作——写只走 tools/reports.py 的 jail。
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from .registry import ToolResult, ToolSpec

SECRET_HINTS = ("secrets", ".ssh", "id_rsa", ".aws", ".netrc")
READ_LIMIT_BYTES = 4096


def _resolve(args: dict[str, Any], ctx: Any, profile: dict[str, Any]) -> tuple[Path | None, ToolResult | None]:
    raw = str(args.get("path", "") or "").strip()
    if not raw:
        return None, ToolResult(False, error="缺少 path", rule="missing_arg")
    lowered = raw.replace("\\", "/").lower()
    if any(hint in lowered for hint in SECRET_HINTS):
        return None, ToolResult(False, error=f"拒绝读凭据类路径 {raw!r}", rule="secret_path")
    base = Path(ctx.project_root)
    candidate = Path(raw)
    resolved = (candidate if candidate.is_absolute() else base / candidate).resolve()
    if profile.get("read_scope") != "all":
        try:
            resolved.relative_to(base.resolve())
        except ValueError:
            return None, ToolResult(False, error=f"读范围只限项目根，拒绝 {raw!r}", rule="read_outside_project")
    return resolved, None


def _rel(path: Path, ctx: Any) -> str:
    try:
        return str(path.relative_to(Path(ctx.project_root).resolve())).replace("\\", "/")
    except ValueError:
        return str(path)


def _list(args: dict[str, Any], ctx: Any, profile: dict[str, Any]) -> ToolResult:
    target, failure = _resolve(args, ctx, profile)
    if failure:
        return failure
    if not target.is_dir():
        return ToolResult(False, error=f"{_rel(target, ctx)} 不是目录", rule="not_a_dir")
    entries = sorted(
        f"{'d' if item.is_dir() else 'f'} {_rel(item, ctx)}" for item in target.iterdir()
    )
    return ToolResult(True, text=f"{_rel(target, ctx)} 下 {len(entries)} 项", data={"entries": entries[:80]})


def _stat(args: dict[str, Any], ctx: Any, profile: dict[str, Any]) -> ToolResult:
    target, failure = _resolve(args, ctx, profile)
    if failure:
        return failure
    if not target.is_file():
        return ToolResult(False, error=f"{_rel(target, ctx)} 不是文件", rule="not_a_file")
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    size = target.stat().st_size
    return ToolResult(
        True,
        text=f"{_rel(target, ctx)} size={size} sha256={digest[:16]}…",
        data={"path": _rel(target, ctx), "size": size, "sha256": digest},
    )


def _read(args: dict[str, Any], ctx: Any, profile: dict[str, Any]) -> ToolResult:
    target, failure = _resolve(args, ctx, profile)
    if failure:
        return failure
    if not target.is_file():
        return ToolResult(False, error=f"{_rel(target, ctx)} 不是文件", rule="not_a_file")
    data = target.read_bytes()[:READ_LIMIT_BYTES]
    text = data.decode("utf-8", errors="replace")
    head = text.splitlines()[:20]
    return ToolResult(
        True,
        text=f"{_rel(target, ctx)} 前 {len(head)} 行",
        data={"path": _rel(target, ctx), "head": head, "truncated": target.stat().st_size > READ_LIMIT_BYTES},
    )


SPECS = (
    ToolSpec("fs.list", "列目录（只读）", {"path": "相对项目根的目录"}, _list),
    ToolSpec("fs.stat", "看文件大小与 sha256（只读）", {"path": "相对项目根的文件"}, _stat),
    ToolSpec("fs.read", "读文件开头（只读，最多 20 行进上下文）", {"path": "相对项目根的文件"}, _read),
)

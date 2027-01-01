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
            pilot_cfg = getattr(ctx, "pilot_config", None)
            if profile.get("shell") == "pilot" and pilot_cfg is not None:
                in_dirs = any(
                    _under(resolved, Path(d).expanduser().resolve())
                    for d in getattr(pilot_cfg, "extra_read_dirs", ())
                )
                in_files = resolved in {Path(f).expanduser().resolve() for f in getattr(pilot_cfg, "extra_read_files", ())}
                if in_dirs or in_files:
                    return resolved, None
            return None, ToolResult(False, error=f"读范围只限项目根与试点批准路径，拒绝 {raw!r}", rule="read_outside_project")
    return resolved, None


def _under(path: Path, directory: Path) -> bool:
    try:
        path.relative_to(directory)
        return True
    except ValueError:
        return False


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
    if target.is_dir():
        # 目录不读正文：给结构化拒绝，交给上层记 blocked_read / 换 fs.list
        return ToolResult(False, error=f"{_rel(target, ctx)} 是目录，fs.read 只读文件", rule="not_a_file")
    if not target.is_file():
        return ToolResult(False, error=f"{_rel(target, ctx)} 不是文件", rule="not_a_file")
    try:
        digest = hashlib.sha256()
        size = 0
        with open(target, "rb") as handle:
            while True:
                chunk = handle.read(65536)
                if not chunk:
                    break
                digest.update(chunk)
                size += len(chunk)
        with open(target, "rb") as handle:
            body = handle.read(READ_LIMIT_BYTES).decode("utf-8", errors="replace")
    except OSError as exc:
        return ToolResult(False, error=f"{_rel(target, ctx)} 读不了：{exc}", rule="unreadable")
    head = body.splitlines()[:20]
    truncated = size > READ_LIMIT_BYTES
    return ToolResult(
        True,
        text=f"{_rel(target, ctx)} size={size} sha256={digest.hexdigest()[:16]}…（截断={truncated}）",
        data={
            "path": _rel(target, ctx),
            "content": body,
            "head": head,
            "size": size,
            "truncated": truncated,
            # digest 一律对**整个文件**算 sha256，不是只算前 N 行
            "sha256": digest.hexdigest(),
        },
    )


SPECS = (
    ToolSpec("fs.list", "列目录（只读）", {"path": "相对项目根的目录"}, _list),
    ToolSpec("fs.stat", "看文件大小与 sha256（只读）", {"path": "相对项目根的文件"}, _stat),
    ToolSpec("fs.read", "读文件正文（只读，正文最多 4KiB 进上下文，sha256 按整文件算）",
            {"path": "相对项目根的文件"}, _read),
)

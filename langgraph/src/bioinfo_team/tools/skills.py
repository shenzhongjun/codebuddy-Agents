"""按需读取技能 reference 的只读工具：`skill.read`（仅登记到需要的档案，如 executor_pilot）。

只允许读 `<repo_root>/skills/` 目录内的文件，拒绝 `..`、绝对路径和符号链接逃逸；
避免把整个手册参考资料一次性塞进 system prompt，也避免用项目 fs 越权读仓库外目录。
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from .registry import ToolResult, ToolSpec

MAX_BYTES = 64 * 1024
MAX_CONTENT_CHARS = 20000


def _read(args: dict[str, Any], ctx: Any, profile: dict[str, Any]) -> ToolResult:
    raw = str(args.get("path", "") or "").strip().replace("\\", "/")
    if not raw or raw.startswith("/") or raw.startswith("~"):
        return ToolResult(False, error=f"path 必须是仓库 skills/ 下的相对路径：{raw!r}", rule="skill_path_rule")
    while raw.startswith("./"):
        raw = raw[2:]
    if not raw.startswith("skills/"):
        raw = "skills/" + raw
    parts = [p for p in raw.split("/") if p]
    if ".." in parts:
        return ToolResult(False, error=f"path 不许含 ..：{raw!r}", rule="skill_path_rule")

    repo_root = getattr(ctx, "repo_root", None)
    if not repo_root:
        return ToolResult(False, error="上下文缺 repo_root，无法定位技能目录", rule="skill_repo_missing")
    skills_root = (Path(repo_root).expanduser().resolve() / "skills").resolve()
    target = (Path(repo_root).expanduser().resolve() / raw).resolve()
    try:
        target.relative_to(skills_root)
    except ValueError:
        return ToolResult(False, error=f"只允许读 skills/ 目录内文件：{raw!r}", rule="skill_path_rule")
    if not target.is_file():
        return ToolResult(False, error=f"技能参考文件不存在：{raw}", rule="skill_not_found")

    data = target.read_bytes()
    if len(data) > MAX_BYTES:
        return ToolResult(False, error=f"技能参考文件过大（{len(data)} 字节 > {MAX_BYTES}）", rule="skill_too_large")
    text = data.decode("utf-8", errors="replace")
    rel = target.relative_to(Path(repo_root).expanduser().resolve()).as_posix()
    truncated = len(text) > MAX_CONTENT_CHARS
    body = text[:MAX_CONTENT_CHARS]
    digest = hashlib.sha256(data).hexdigest()
    return ToolResult(
        True,
        text=f"{rel}（{len(data)} 字节，sha256={digest[:16]}…，截断={truncated}）",
        data={
            "path": rel,
            "content": body,
            "truncated": truncated,
            "size": len(data),
            "sha256": digest,
        },
    )


SPECS = (
    ToolSpec(
        "skill.read",
        "按需读技能参考资料（仅限仓库 skills/ 目录内相对路径，如 bioinfo-executor/references/甲基化关键点.md）",
        {"path": "skills/ 下的相对路径，可省略开头的 skills/"},
        _read,
    ),
)

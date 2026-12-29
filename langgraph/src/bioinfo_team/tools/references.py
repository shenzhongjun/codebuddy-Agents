"""参考资料（基线）登记：计划里声明的 `baseline_refs` 必须真实存在。

存在性在这里校验，避免"计划说参考了 A、实际文件不在"这种静默漂移；
缺文件不让流程自己补，直接变成 blocker 让人看见。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .registry import ToolResult, ToolSpec

REF_HINTS = ("ref", "baseline", "对照", "基线")


def check_refs(root: str | Path, refs: list[str]) -> tuple[list[str], list[str]]:
    """返回 (存在的相对路径, 缺失的相对路径)。"""
    base = Path(root).resolve()
    found: list[str] = []
    missing: list[str] = []
    for raw in refs or []:
        candidate = (base / raw).resolve()
        try:
            rel = str(candidate.relative_to(base)).replace("\\", "/")
        except ValueError:
            missing.append(raw)
            continue
        (found if candidate.is_file() else missing).append(rel)
    return found, missing


def _list(args: dict[str, Any], ctx: Any, profile: dict[str, Any]) -> ToolResult:
    base = Path(ctx.project_root).resolve() / "inputs"
    if not base.is_dir():
        return ToolResult(True, text="inputs/ 不存在（视为无参考资料）", data={"refs": []})
    refs = sorted(
        str(path.relative_to(Path(ctx.project_root).resolve())).replace("\\", "/")
        for path in base.rglob("*")
        if path.is_file()
    )
    return ToolResult(True, text=f"{len(refs)} 份参考资料", data={"refs": refs[:40]})


SPECS = (
    ToolSpec("references.list", "列出项目 inputs/ 下的参考资料（只读）", {}, _list),
)

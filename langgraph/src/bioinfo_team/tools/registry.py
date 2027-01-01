"""工具注册表：工具 id → 实现 + 参数表；按档案（capabilities.toml）决定谁能用哪些。

铁律 2：节点只说"我是 orchestrator/executor 档案"，绝不自己列工具名；
`tools_for(profile)` 是本模块唯一的出口。

调用链固定为 `execute(tool_id, args, ctx, profile_name)`：
1) 档案里没有该工具 → 拒绝（rule=tool_not_allowed）；
2) 参数表对不上 → 拒绝（rule=unknown_arg），模型不能夹带路径之类的私货；
3) 交给具体实现，实现内部再做 policy 检查（命令白名单 / 写路径 jail）。
"""

from __future__ import annotations

import hashlib
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

CAPABILITIES_PATH = Path(__file__).resolve().parent.parent / "policy" / "capabilities.toml"


class CapabilityError(RuntimeError):
    """capabilities.toml 缺失/解析失败/档案不存在。"""


@dataclass
class ToolResult:
    ok: bool
    text: str = ""
    data: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    rule: str = ""

    def digest(self) -> str:
        """给模型看的单行结果（绝不回传大段 stdout）。"""
        if self.ok:
            return f"ok: {self.text}" if self.text else "ok"
        return f"denied: {self.error}（规则 {self.rule}）"


@dataclass(frozen=True)
class ToolSpec:
    id: str
    description: str
    params: dict[str, str]
    fn: Callable[[dict[str, Any], Any, dict[str, Any]], ToolResult]


def load_capabilities(path: Path | None = None) -> tuple[dict, str]:
    """返回 (内容, sha256)；解析失败即抛错，不做兜底默认值。"""
    target = Path(path) if path is not None else CAPABILITIES_PATH
    try:
        data = target.read_bytes()
    except OSError as exc:
        raise CapabilityError(f"读不到能力清单：{target}：{exc}") from exc
    try:
        parsed = tomllib.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise CapabilityError(f"能力清单无法解析：{target}：{exc}") from exc
    profiles = parsed.get("profiles")
    if not isinstance(profiles, dict) or not profiles:
        raise CapabilityError(f"能力清单缺少 [profiles.*]：{target}")
    return parsed, hashlib.sha256(data).hexdigest()


def profile(name: str, capabilities: dict | None = None) -> dict[str, Any]:
    data = capabilities if capabilities is not None else load_capabilities()[0]
    profiles = data["profiles"]
    if name not in profiles:
        raise CapabilityError(f"未知工具档案：{name}（可选：{sorted(profiles)}）")
    return profiles[name]


def _specs() -> dict[str, ToolSpec]:
    from . import fs, jobs, pilot, references, reports, shell, skills

    return {
        spec.id: spec
        for spec in (
            *fs.SPECS,
            *shell.SPECS,
            *reports.SPECS,
            *references.SPECS,
            *skills.SPECS,
            *pilot.SPECS,
            *jobs.SPECS,
        )
    }


def known_tool_ids() -> list[str]:
    return sorted(_specs())


def tools_for(profile_name: str, capabilities: dict | None = None) -> list[ToolSpec]:
    allowed = profile(profile_name, capabilities).get("tools", [])
    specs = _specs()
    missing = [tool_id for tool_id in allowed if tool_id not in specs]
    if missing:
        raise CapabilityError(f"档案 {profile_name} 引用了未注册的工具：{missing}")
    return [specs[tool_id] for tool_id in allowed]


def execute(tool_id: str, args: dict[str, Any], ctx: Any, profile_name: str) -> ToolResult:
    specs = _specs()
    if tool_id not in specs:
        return ToolResult(False, error=f"未注册的工具 {tool_id}", rule="unknown_tool")
    allowed = profile(profile_name).get("tools", [])
    if tool_id not in allowed:
        return ToolResult(False, error=f"档案 {profile_name} 不含工具 {tool_id}", rule="tool_not_allowed")
    spec = specs[tool_id]
    unknown = [key for key in (args or {}) if key not in spec.params]
    if unknown:
        return ToolResult(False, error=f"工具 {tool_id} 不接受参数 {unknown}（路径一律由框架生成）", rule="unknown_arg")
    return spec.fn(dict(args or {}), ctx, profile(profile_name))

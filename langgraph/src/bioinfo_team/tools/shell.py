"""shell 工具：白名单命令执行 + 大块输出落盘。

铁律 3：命令 stdout 超过 8KiB 不许进 state —— 全文写到 `workspace/shell/<sha16>.log`，
state 里只留 `stdout_path` + `stdout_sha256` + 前 40 行。

被 policy 拒绝的命令不进 subprocess，直接返回结构化理由并记 `exit_code=-1`。
"""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path
from typing import Any

from ..policy import commands as cmd_policy
from ..policy import paths as path_policy
from ..runtime.state import SHELL_STDOUT_INLINE_BYTES, SHELL_STDOUT_TAIL_LINES
from .registry import ToolResult, ToolSpec

TIMEOUT_S = 120
LINE_CLIP = 200
SENSITIVE_HINTS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD")


def _clean_env() -> dict[str, str]:
    return {
        key: value
        for key, value in os.environ.items()
        if not any(hint in key.upper() for hint in SENSITIVE_HINTS)
    }


def _entry(cmd: str, exit_code: int, stdout: str, root: Path) -> dict[str, Any]:
    """把一次执行整理成 ShellLog 条目；大块正文落盘。"""
    raw = stdout.encode("utf-8")
    if len(raw) <= SHELL_STDOUT_INLINE_BYTES:
        rel_path = None
        digest = None
        text = stdout
    else:
        digest = hashlib.sha256(raw).hexdigest()
        rel_path = path_policy.shell_log_path(digest[:16])
        target = path_policy.resolve_write(root, rel_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        text = stdout
    head = [line[:LINE_CLIP] for line in text.splitlines()[:SHELL_STDOUT_TAIL_LINES]]
    return {
        "cmd": cmd,
        "exit_code": exit_code,
        "stdout_path": rel_path,
        "stdout_sha256": digest,
        "stdout_head": head,
    }


def run(args: dict[str, Any], ctx: Any, profile: dict[str, Any]) -> ToolResult:
    mode = str(profile.get("shell", "") or "")
    if mode not in ("allowlist", "readonly", "pilot"):
        entry = {
            "cmd": str(args.get("cmd", "")),
            "exit_code": -1,
            "stdout_path": None,
            "stdout_sha256": None,
            "stdout_head": [],
        }
        return ToolResult(
            False,
            text="档案不许用 shell",
            data={"shell_log": entry},
            error=f"档案 {profile.get('label', '?')} 没有 shell 权限",
            rule="shell_not_allowed",
        )

    cmd = str(args.get("cmd", "") or "").strip()
    root = Path(ctx.project_root).resolve()
    pilot_cfg = getattr(ctx, "pilot_config", None) if mode == "pilot" else None
    decision = cmd_policy.check_shell(cmd, root, mode, pilot_cfg=pilot_cfg)
    if not decision.allowed:
        entry = {
            "cmd": cmd,
            "exit_code": -1,
            "stdout_path": None,
            "stdout_sha256": None,
            "stdout_head": [f"拒绝：{decision.reason}"[:LINE_CLIP]],
        }
        return ToolResult(False, text="命令被拒绝", data={"shell_log": entry}, error=decision.reason, rule=decision.rule)

    timeout_s = int(getattr(pilot_cfg, "shell_timeout_s", TIMEOUT_S)) if pilot_cfg is not None else TIMEOUT_S
    try:
        completed = subprocess.run(  # noqa: S602 - 已过白名单与路径检查
            cmd,
            shell=True,
            cwd=decision.cwd or str(root),
            capture_output=True,
            text=True,
            timeout=timeout_s,
            env=_clean_env(),
            check=False,
        )
    except subprocess.TimeoutExpired:
        entry = {
            "cmd": cmd,
            "exit_code": -2,
            "stdout_path": None,
            "stdout_sha256": None,
            "stdout_head": [f"超时 {timeout_s}s"],
        }
        return ToolResult(False, text="命令超时", data={"shell_log": entry}, error="timeout", rule="timeout")
    except OSError as exc:
        entry = {
            "cmd": cmd,
            "exit_code": -3,
            "stdout_path": None,
            "stdout_sha256": None,
            "stdout_head": [str(exc)[:LINE_CLIP]],
        }
        return ToolResult(False, text="命令无法启动", data={"shell_log": entry}, error=str(exc), rule="os_error")

    entry = _entry(cmd, completed.returncode, completed.stdout or "", root)
    tail = (completed.stdout or "").splitlines()[:3]
    text = f"`{cmd}` 退出码 {completed.returncode}，前几行：{tail}"
    return ToolResult(True, text=text, data={"shell_log": entry, "stderr_head": (completed.stderr or "").splitlines()[:5]})


SPECS = (
    ToolSpec("shell.run", "跑一条只读白名单命令（无重定向、无管道）", {"cmd": "命令字符串"}, run),
)

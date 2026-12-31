"""独立性锁 2：审核员的读黑名单（**先规范化路径，再按前缀判定**）。

为什么要有这把锁：审核子图能读项目目录，如果它顺手读了执行体的阶段报告或主管的派活简报，
就等于"照着执行体的自述打分"，独立性当场失效。

P2 整改（MF-1）后，判定顺序固定为：
1. **规范化**：反斜杠转 `/`、去掉 `./`、折叠 `//`、拒绝绝对路径与 `..` 逃逸；
   有项目根时用 `realpath` 比对（防符号链接逃逸），目录补尾 `/`；
2. **黑名单**：`reports/`（只放行 `reports/工作报告.md` 一个文件）、`supervisor/`、
   `workspace/`（含 `audit_briefs/`）、凭据类路径一律拒，记 `blocked_read`；
3. 其余放行（`inputs/`、`deliverable/`、`scripts/`、项目根散文件、`skills/*/references/`）。

注意：`reports`（目录，不带斜杠）与 `./reports/stage1.md`、`reports/../reports/x.md`
都在第 1 步就被规范化/拒绝，绕不过去。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass

# 命中即拒的前缀（相对项目根，统一用 / 分隔，目录带尾 /）
BLOCK_PREFIXES = (
    "supervisor/",
    "workspace/",
    "audit_briefs/",
)
# reports/ 下唯一放行的文件（收工报告本身）
REPORT_ALLOW_EXACT = ("reports/工作报告.md",)
SECRET_HINTS = ("secrets.toml", ".ssh", "id_rsa", ".aws", ".netrc")
ABS_WINDOWS_RE = re.compile(r"^[A-Za-z]:")


@dataclass(frozen=True)
class Decision:
    allowed: bool
    rule: str
    reason: str
    path: str = ""  # 规范化后的路径（拒绝时为空）


def _clean(raw: str) -> str:
    text = str(raw or "").strip().replace("\\", "/")
    while "//" in text:
        text = text.replace("//", "/")
    while text.startswith("./"):
        text = text[2:]
    return text


def normalize(path: str, *, root: str | os.PathLike[str] | None = None) -> tuple[str, str]:
    """规范化成"项目内相对路径"。返回 (规范化路径, 拒绝规则)；规则为空表示通过。

    有 `root` 时额外用 `realpath` 校验（防 `..`、防符号链接跳出项目目录），
    并按真实文件类型给目录补尾 `/`；没有 `root` 时只做词法规范化。
    """
    text = _clean(path)
    if not text:
        return "", "empty_path"
    if text.startswith("/") or text.startswith("~") or ABS_WINDOWS_RE.match(text):
        return "", "path_outside_project"
    parts = [item for item in text.split("/") if item]
    if ".." in parts:
        return "", "path_outside_project"
    if not parts:
        return "", "empty_path"
    lexical = "/".join(parts)

    if root is None:
        return lexical, ""

    base = os.path.realpath(str(root))
    target = os.path.realpath(os.path.join(base, lexical))
    if target != base and not target.startswith(base + os.sep):
        return "", "path_outside_project"
    if target == base:
        return "", "empty_path"
    rel = os.path.relpath(target, base).replace("\\", "/")
    if os.path.isdir(target):
        rel = rel + "/"
    return rel, ""


def check_audit_shell(cmd: str, *, root: str | os.PathLike[str]) -> Decision:
    """审核员只读 shell 预检：先过命令白名单，再对每个非选项参数过读黑名单（防 shell 绕路读产物）。"""
    import shlex
    from pathlib import Path

    from ..policy import commands as cmd_policy

    raw = str(cmd or "").strip()
    base = cmd_policy.check_shell(raw, Path(root), "readonly")
    if not base.allowed:
        return Decision(False, base.rule or "shell_denied", f"只读命令白名单拒绝：{base.reason}")
    try:
        argv = shlex.split(raw)
    except ValueError as exc:
        return Decision(False, "shell_parse", f"命令参数解析失败：{exc}")
    for token in argv[1:]:
        if not token or token.startswith("-"):
            continue
        checked = check_read(token, root=root)
        if not checked.allowed:
            return Decision(False, checked.rule, f"命令参数 {token!r} 命中读取限制：{checked.reason}")
    return Decision(True, "", "只读命令与参数路径均通过")


def check_read(
    path: str,
    *,
    root: str | os.PathLike[str] | None = None,
    extra_forbidden: tuple[str, ...] = (),
) -> Decision:
    """审核员能不能读这个路径。`root` 给了就按真实路径判（推荐），不给只做词法判。"""
    norm, rule = normalize(path, root=root)
    if rule:
        reason = {
            "empty_path": "路径为空或指向项目根",
            "path_outside_project": f"只接受项目内相对路径且不许含 ..，拒绝 {str(path)!r}",
        }.get(rule, "路径不合规")
        return Decision(False, rule, reason)

    lowered = norm.lower()
    for hint in SECRET_HINTS:
        if hint in lowered:
            return Decision(False, "secret_path", f"拒绝读凭据类路径 {norm!r}")

    for prefix in extra_forbidden:
        cleaned = _clean(prefix)
        if cleaned and norm.startswith(cleaned):
            return Decision(False, "blocked_read", f"{cleaned} 属于执行体产物，审核员禁读")

    if norm.startswith("reports/") or norm == "reports":
        if norm in REPORT_ALLOW_EXACT:
            return Decision(True, "", "收工报告可以读", norm)
        return Decision(
            False, "blocked_read",
            "reports/ 下只放行 reports/工作报告.md（执行体报告与历史审核报告一律禁读）",
        )

    head = norm.split("/", 1)[0]
    for prefix in BLOCK_PREFIXES:
        if head == prefix.rstrip("/"):
            where = {
                "supervisor/": "派活简报",
                "workspace/": "运行期日志/他人的简报快照",
                "audit_briefs/": "审核简报快照",
            }[prefix]
            return Decision(False, "blocked_read", f"{prefix} 是{where}，审核员禁读")

    return Decision(True, "", "项目输入/交付目录，允许读", norm)

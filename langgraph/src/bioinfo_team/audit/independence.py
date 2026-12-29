"""独立性锁 2：审核员的读黑名单（**按路径前缀判定，不按关键词**）。

为什么要有这把锁：审核子图能读项目目录，如果它顺手读了执行体的阶段报告或主管的派活简报，
就等于"照着执行体的自述打分"，独立性当场失效。这里把"审核员不许读什么"写成前缀规则，
命中即拒，并把拒绝记成 `blocked_read`（进报告"未验证项"，不进 findings）。

允许读：`inputs/`、`deliverable/`、`scripts/`、项目根下的散文件、以及自己那份 brief 快照。
一律拒：`supervisor/`（派活简报）、`reports/`（执行体报告与历史审核报告，只有 `reports/工作报告*` 例外）、
`workspace/`（命令日志与别人的 brief 快照）、凭据类路径、绝对路径与含 `..` 的路径。
"""

from __future__ import annotations

from dataclasses import dataclass

# 命中即拒的前缀（相对项目根，统一用 / 分隔）
BLOCK_PREFIXES = ("supervisor/", "workspace/")
# reports/ 下唯一放行的前缀：收工报告本身
REPORT_ALLOW_PREFIXES = ("reports/工作报告",)
SECRET_HINTS = ("secrets.toml", ".ssh", "id_rsa", ".aws", ".netrc")


@dataclass(frozen=True)
class Decision:
    allowed: bool
    rule: str
    reason: str


def _normalize(path: str) -> str:
    return str(path or "").strip().replace("\\", "/")


def check_read(path: str, *, own_brief: str = "", extra_forbidden: tuple[str, ...] = ()) -> Decision:
    """审核员能不能读这个相对路径。`own_brief` 是自己那份快照（唯一放行的 workspace 文件）。"""
    norm = _normalize(path)
    if not norm:
        return Decision(False, "empty_path", "路径为空")
    if norm.startswith("/") or norm.startswith("~"):
        return Decision(False, "path_outside_project", f"只接受项目内相对路径，拒绝 {norm!r}")
    parts = [item for item in norm.split("/") if item]
    if ".." in parts:
        return Decision(False, "path_outside_project", f"路径不许含 ..，拒绝 {norm!r}")

    lowered = norm.lower()
    for hint in SECRET_HINTS:
        if hint in lowered:
            return Decision(False, "secret_path", f"拒绝读凭据类路径 {norm!r}")

    if own_brief and norm == _normalize(own_brief):
        return Decision(True, "", "自己的审核简报快照")

    for prefix in extra_forbidden:
        if prefix and norm.startswith(_normalize(prefix)):
            return Decision(False, "blocked_read", f"{prefix} 属于执行体产物，审核员禁读")

    for prefix in BLOCK_PREFIXES:
        if norm.startswith(prefix):
            where = "派活简报" if prefix == "supervisor/" else "运行期日志/他人简报快照"
            return Decision(False, "blocked_read", f"{prefix} 是{where}，审核员禁读")

    if norm.startswith("reports/"):
        if norm.startswith(REPORT_ALLOW_PREFIXES):
            return Decision(True, "", "收工报告可以读")
        return Decision(False, "blocked_read", "reports/ 下除工作报告外一律禁读（执行体报告与历史审核报告）")

    return Decision(True, "", "项目输入/交付目录，允许读")

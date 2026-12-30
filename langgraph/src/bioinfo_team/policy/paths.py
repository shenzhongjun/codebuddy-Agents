"""写路径 jail：报告路径由框架生成，模型不能指定（铁律 4）。

允许写的地方只有三处，都在项目根下：`reports/`、`supervisor/`、`workspace/`。
`inputs/` 及项目根其它内容一律只读；仓库目录任何时候都不许写。

文件名由本模块按"种类 + stage_id"拼出来，模型只给内容：
    reports/<stage_id>.md          执行体阶段报告（首发）
    reports/<stage_id>_r<n>.md     执行体返工报告（第 n>1 轮，不覆盖首发）
    reports/审核1-<stage_id>-r<n>.md  逐步审核报告
    reports/审核2-r<n>.md            终审报告
    reports/工作报告.md             正常收工报告
    reports/工作报告-未完成.md      阻断时的报告（标题含"未完成"）
    supervisor/需求表.md
    supervisor/计划书.md
    supervisor/派活-<stage_id>.md
    supervisor/派活-<stage_id>-r<round>.md   回炉时的第二份派活
    workspace/shell/<sha16>.log    大块 stdout 落盘
    workspace/audit_briefs/<family>_<stage>_r<n>.json  审核简报快照
"""

from __future__ import annotations

import re
from pathlib import Path

WRITE_DIRS = ("reports", "supervisor", "workspace")
READONLY_HINT = "inputs/"

STAGE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")

REPORT_DONE = "reports/工作报告.md"
REPORT_BLOCKED = "reports/工作报告-未完成.md"
REQUIREMENT_DOC = "supervisor/需求表.md"
PLAN_DOC = "supervisor/计划书.md"


class JailError(RuntimeError):
    """写路径越界或文件名不合法。"""


def project_root(path: str | Path) -> Path:
    root = Path(path).expanduser().resolve()
    if not root.is_dir():
        raise JailError(f"项目根不存在或不是目录：{root}")
    return root


def check_stage_id(stage_id: str) -> str:
    if not STAGE_ID_RE.match(stage_id or ""):
        raise JailError(f"stage_id 不合法：{stage_id!r}（只允许字母数字下划线短横，最多 32 字符，如 stage-1）")
    return stage_id


def ensure_layout(root: str | Path) -> list[str]:
    """建好三个可写子目录，返回新建/已存在的相对路径清单（幂等）。"""
    base = project_root(root)
    created: list[str] = []
    for name in WRITE_DIRS:
        target = base / name
        if not target.exists():
            target.mkdir(parents=True)
            created.append(name + "/")
        elif target.is_dir():
            created.append(name + "/")
        else:
            raise JailError(f"{target} 存在但不是目录")
    return created


def resolve_write(root: str | Path, rel_path: str) -> Path:
    """把相对路径解析到可写区；越界/绝对路径/`..` 一律拒绝。"""
    base = project_root(root)
    if not rel_path or rel_path.startswith("/") or rel_path.startswith("\\"):
        raise JailError(f"写路径必须是相对路径：{rel_path!r}")
    candidate = (base / rel_path).resolve()
    try:
        rel = candidate.relative_to(base)
    except ValueError as exc:
        raise JailError(f"写路径越出项目根：{rel_path!r}") from exc
    parts = rel.parts
    if not parts or parts[0] not in WRITE_DIRS:
        raise JailError(
            f"写路径只允许落在 {'/'.join(WRITE_DIRS)} 下，拒绝 {rel_path!r}"
        )
    if ".." in rel_path.replace("\\", "/").split("/"):
        raise JailError(f"写路径不许含 ..：{rel_path!r}")
    return candidate


def stage_report_path(stage_id: str, round_no: int = 1, run_no: int = 1) -> str:
    """执行体阶段报告：首发 `reports/<stage>.md`，返工 `reports/<stage>_r<n>.md`（不覆盖首发）。

    第 2 轮起的 run 再加 `__run<n>` 后缀，保证不覆盖首轮那几份（NF-2 边界）。
    """
    check_stage_id(stage_id)
    suffix = _run_suffix(run_no)
    if int(round_no) <= 1:
        return f"reports/{stage_id}{suffix}.md"
    if int(round_no) > 9:
        raise JailError(f"round 超出范围：{round_no}")
    return f"reports/{stage_id}_r{int(round_no)}{suffix}.md"


STAGE_REPORT_RE = re.compile(
    r"^reports/(?P<stem>[A-Za-z0-9_-]+?)(?P<round>_r\d+)?(?P<run>__run\d+)?\.md$"
)


def resolve_run_path(path: str, run_no: int = 1) -> str:
    """把计划里的首发路径映射到"当前 run 实际会写的名字"。

    覆盖四种组合（NF-3）：
    - 首发：`reports/<stage>.md`（run1 保持原样）
    - 返工：`reports/<stage>_r<n>.md`
    - run2：`reports/<stage>__run2.md`
    - 返工 + run2：`reports/<stage>_r<n>__run2.md`
    已经带 `__run<n>` 的原样返回，不会重复加后缀；不是 `reports/*.md` 的原样返回。
    """
    text = str(path or "")
    match = STAGE_REPORT_RE.match(text)
    if not match:
        return text
    if match.group("run"):
        return text
    if int(run_no or 1) == 1:
        return text
    return f"reports/{match.group('stem')}{match.group('round') or ''}{_run_suffix(run_no)}.md"


def _run_suffix(run_no: int) -> str:
    """第 2 轮及以后的 run 加文件名后缀，保证不覆盖上一轮产物（NF-2）；首个 run 保持旧命名。"""
    run_no = int(run_no or 1)
    if run_no < 1:
        raise JailError(f"run 序号超出范围：{run_no}")
    return "" if run_no == 1 else f"__run{run_no}"


def audit_step_report_path(stage_id: str, round_no: int, run_no: int = 1) -> str:
    check_stage_id(stage_id)
    if int(round_no) < 1 or int(round_no) > 9:
        raise JailError(f"round 超出范围：{round_no}")
    return f"reports/审核1-{stage_id}-r{int(round_no)}{_run_suffix(run_no)}.md"


def audit_final_report_path(round_no: int, run_no: int = 1) -> str:
    if int(round_no) < 1 or int(round_no) > 9:
        raise JailError(f"round 超出范围：{round_no}")
    return f"reports/审核2-r{int(round_no)}{_run_suffix(run_no)}.md"


def blocked_report_path(run_no: int = 1) -> str:
    if int(run_no or 1) == 1:
        return REPORT_BLOCKED
    return f"reports/工作报告-未完成{_run_suffix(run_no)}.md"


def done_report_path(run_no: int = 1) -> str:
    if int(run_no or 1) == 1:
        return REPORT_DONE
    return f"reports/工作报告{_run_suffix(run_no)}.md"


def dispatch_path(stage_id: str, round_no: int = 1, run_no: int = 1) -> str:
    check_stage_id(stage_id)
    suffix = _run_suffix(run_no)
    if round_no <= 1:
        return f"supervisor/派活-{stage_id}{suffix}.md"
    if round_no < 1 or round_no > 9:
        raise JailError(f"round 超出范围：{round_no}")
    return f"supervisor/派活-{stage_id}-r{round_no}{suffix}.md"


def requirement_doc_path(run_no: int = 1) -> str:
    """需求表：首轮 `supervisor/需求表.md`，第 2 轮起 `supervisor/需求表__run2.md`（不覆盖上一轮）。"""
    return f"supervisor/需求表{_run_suffix(run_no)}.md"


def plan_doc_path(run_no: int = 1) -> str:
    return f"supervisor/计划书{_run_suffix(run_no)}.md"


def shell_log_path(digest: str) -> str:
    if not re.match(r"^[0-9a-f]{16}$", digest or ""):
        raise JailError(f"shell 日志名必须是 16 位十六进制，收到 {digest!r}")
    return f"workspace/shell/{digest}.log"


def is_readonly(root: str | Path, path: str | Path) -> bool:
    base = project_root(root)
    candidate = Path(path)
    candidate = (candidate if candidate.is_absolute() else base / candidate).resolve()
    try:
        rel = candidate.relative_to(base)
    except ValueError:
        return True  # 项目外的路径一律当只读（读可以，写一律走 resolve_write）
    return not rel.parts or rel.parts[0] not in WRITE_DIRS

"""图状态字段定义（P1：state v2）。

P0 只定义字段、不写；P1 起节点才往里写。v2 与 v1 的差别（见 docs/p1-acceptance.md）：

新增：`run`、`provenance.capabilities_sha256`、`stage_runtime`、`handoff_checks`、
`artifacts`、`model_calls`、`report_paths`、`shell_log`、`blockers`。

硬规则（由 `check_state` 在每次节点返回后强制）：
- 单个字段序列化后 > 16KiB 即失败（大块正文一律落盘，state 只留路径 + 哈希 + 前 40 行）；
- 禁存 key、prompt 全文、模型响应全文；节点只存 `prompt_hash` / `response_sha256`；
- `executor_claims` 在 validate_handoff 时不得为空（由节点负责，状态层只提供字段）。

v1 存档不迁移：`ensure_supported_version` 遇到 v1 直接报错，要求用户按提示备份重建。
"""

from __future__ import annotations

import json
import operator
from typing import Annotated, Any, Literal, TypedDict

STATE_VERSION = 2
MAX_FIELD_BYTES = 16 * 1024
MAX_STAGES = 8
MAX_REWORK = 2
RECURSION_LIMIT = 80
EXECUTOR_MAX_TURNS = 8
SHELL_STDOUT_TAIL_LINES = 40
SHELL_STDOUT_INLINE_BYTES = 8 * 1024

PROJECT_TYPES = ("gwas", "methylation", "support")
PROJECT_TYPE = Literal["gwas", "methylation", "support"]
STAGE_STATUSES = ("running", "done", "blocked", "rework")
VERDICTS = ("通过", "偏差", "打回", "升级")
GATE_KINDS = (
    "需求口径",
    "参数版本",
    "来源冲突",
    "交付增删",
    "疑点",
    "阶段放行",
    "验收",
    "收工",
)

# 出现在 state 里即视为违规的键名（key / prompt 全文 / 响应全文）
FORBIDDEN_KEYS = frozenset({
    "api_key",
    "apikey",
    "secret",
    "secrets",
    "token",
    "password",
    "prompt",
    "prompt_text",
    "system_prompt",
    "response_text",
    "stdout",
    "stderr",
    "messages",
})


class StateContractError(RuntimeError):
    """状态契约被破坏（字段过大、含禁用键、版本不符）。"""


# --------------------------------------------------------------------------- 值对象


class ProjectIdentity(TypedDict):
    name: str
    root: str
    type: PROJECT_TYPE


class RunInfo(TypedDict):
    run_id: str
    mode: Literal["fresh", "resume"]
    fake_now: str
    provider: str


class Provenance(TypedDict):
    repo_commit: str | None
    prompt_bundle_hash: str
    model_map: dict[str, str]
    graph_version: str
    capabilities_sha256: str


class RequirementItem(TypedDict):
    key: str
    value: str
    source: Literal["用户决策", "客户需求"]
    explicit: bool


class Ambiguity(TypedDict):
    item: str
    why: str
    options: list[str]


class Requirement(TypedDict):
    items: list[RequirementItem]
    ambiguities: list[Ambiguity]


class Stage(TypedDict):
    stage_id: str
    name: str
    baseline_refs: list[str]
    script_paths: list[str]
    expected_artifacts: list[str]
    checklist: list[str]


class Plan(TypedDict):
    stages: list[Stage]
    cursor: int


class SelfCheck(TypedDict):
    steps: list[str]
    versions: dict[str, str]
    commands: list[str]
    deviations: list[str]


class ExecutorClaim(TypedDict):
    abs_paths: list[str]
    self_check: SelfCheck
    open_issues: list[str]


class StageRuntime(TypedDict):
    stage_id: str
    round: int
    status: Literal["running", "done", "blocked", "rework"]
    blockers: list[str]


class HandoffCheck(TypedDict):
    stage_id: str
    round: int
    ok: bool
    missing: list[str]


class Artifact(TypedDict):
    path: str
    sha256: str
    size: int
    produced_by: str
    kind: Literal["交付", "过程物", "报告"]


class ModelCall(TypedDict):
    node: str
    slot: str
    provider: str
    prompt_hash: str
    response_sha256: str
    turn: int


class ShellLog(TypedDict):
    cmd: str
    exit_code: int
    stdout_path: str | None
    stdout_sha256: str | None
    stdout_head: list[str]


class StepAudit(TypedDict):
    stage_id: str
    round: int
    verdict: str
    findings: list[str]
    evidence: list[str]
    report_path: str
    audit_thread_id: str
    prompt_hash: str


class FinalAudit(TypedDict):
    receipt_check: dict[str, bool]
    deliverable_diff: dict[str, list[str]]
    numbers: dict[str, Any]
    requirement_matrix: list[dict[str, str]]
    verdict: str


class Gate(TypedDict):
    gate_id: str
    stage_id: str
    kind: str
    question: str
    evidence: str
    options: list[dict[str, str]]
    recommendation: str
    asked_at: str
    answer: str | None
    answered_at: str | None
    checkpoint_id: str | None


class Rework(TypedDict):
    stage_id: str
    count: int
    scope: list[str]


class AuditBrief(TypedDict):
    """协议 §2「派发三样」——审核子图的唯一合法输入（恰好四个键）。"""

    baseline_paths: list[str]
    target_dir: str
    step_checklist: list[str]
    project_type: PROJECT_TYPE


# --------------------------------------------------------------------------- reducer


def merge_artifacts(left: list[Artifact], right: list[Artifact]) -> list[Artifact]:
    """按 path 去重（后写的覆盖先写的），保证续跑/回炉不产生重复条目。"""
    merged: dict[str, Artifact] = {}
    order: list[str] = []
    for item in list(left or []) + list(right or []):
        path = item["path"]
        if path not in merged:
            order.append(path)
        merged[path] = item
    return [merged[path] for path in order]


def merge_unique_str(left: list[str], right: list[str]) -> list[str]:
    """字符串列表去重追加（blockers 用）。"""
    out: list[str] = []
    for item in list(left or []) + list(right or []):
        if item not in out:
            out.append(item)
    return out


# --------------------------------------------------------------------------- 主状态


class ProjectState(TypedDict, total=False):
    """主图状态 v2。thread_id = `proj:<项目名>`（`--new-run` 见 runtime.checkpointer）。"""

    project: ProjectIdentity
    run: RunInfo
    provenance: Provenance
    requirement: Requirement
    plan: Plan
    stage_runtime: StageRuntime
    executor_claims: dict[str, ExecutorClaim]  # 永不进入审核投影
    handoff_checks: Annotated[list[HandoffCheck], operator.add]
    artifacts: Annotated[list[Artifact], merge_artifacts]
    model_calls: Annotated[list[ModelCall], operator.add]
    shell_log: Annotated[list[ShellLog], operator.add]
    blockers: Annotated[list[str], merge_unique_str]
    # 已解决的 blocker 记录（{code,resolved,resolved_at,resolved_reason}）；旧存档没有这个键
    blocker_history: list[dict[str, Any]]
    report_paths: dict[str, str]
    # 以下四格 P1 恒空不写，留给 P2/P3
    step_audits: list[StepAudit]
    final_audit: FinalAudit
    gates: list[Gate]
    rework: Rework


class StepAuditState(TypedDict, total=False):
    """逐步审核子图状态（刻意极简：装不下执行体解释）。"""

    brief: AuditBrief
    findings: list[str]
    evidence: list[str]
    verdict: str
    report_path: str  # 框架预分配，不由 LLM 命名


class FinalAuditState(TypedDict, total=False):
    """终审子图状态：多给需求原文与参考项目路径，仍不含 executor_claims。"""

    brief: AuditBrief
    requirement_items: list[RequirementItem]
    reference_project: str
    findings: list[str]
    evidence: list[str]
    verdict: str
    report_path: str


class AuditResult(TypedDict):
    """子图回父图的唯一形态。"""

    stage_id: str
    round: int
    verdict: str
    findings: list[str]
    evidence: list[str]
    report_path: str
    audit_thread_id: str
    prompt_hash: str


# --------------------------------------------------------------------------- 契约校验


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def ensure_supported_version(found: int | None) -> None:
    """v1 存档不迁移：明确报错并给出两步命令（备份 + 重建），绝不自动删库。"""
    if found is None or found == STATE_VERSION:
        return
    raise StateContractError(
        f"存档版本不兼容：库里 state_version={found}，当前代码要求 {STATE_VERSION}。"
        f"P1 不做迁移。两步处理：\n"
        f"  1) 备份：mv <state_dir>/checkpoints.sqlite <state_dir>/checkpoints.sqlite.v{found}.bak\n"
        f"  2) 重建：重跑 `bioinfo-team run ...`（会自动建新库）"
    )


def _iter_keys(value: Any, path: str = ""):
    if isinstance(value, dict):
        for key, item in value.items():
            yield f"{path}.{key}" if path else str(key)
            yield from _iter_keys(item, f"{path}.{key}" if path else str(key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _iter_keys(item, f"{path}[{index}]")


def check_state(state: dict) -> None:
    """节点返回后调用：单字段 <= 16KiB、无禁用键。违反即抛 StateContractError。"""
    problems: list[str] = []
    for key, value in state.items():
        size = len(canonical_json(value).encode("utf-8"))
        if size > MAX_FIELD_BYTES:
            problems.append(f"字段 {key} 序列化后 {size} 字节，超过上限 {MAX_FIELD_BYTES}")
    for dotted in _iter_keys(state):
        leaf = dotted.rsplit(".", 1)[-1].split("[", 1)[0]
        if leaf in FORBIDDEN_KEYS:
            problems.append(f"状态里出现禁用键 {dotted}（不许存 key / prompt 全文 / 响应全文）")
    if problems:
        raise StateContractError("状态契约被破坏：" + "；".join(problems))


def resolved_codes(state: dict) -> set[str]:
    """已经在 blocker_history 里标为 resolved 的 code 集合。"""
    return {
        str(item.get("code"))
        for item in (state.get("blocker_history") or [])
        if isinstance(item, dict) and item.get("resolved")
    }


def blocked_reasons(state: dict) -> list[str]:
    """真阻断项；`ambiguity:` 前缀是待确认项，不算阻断；已 resolved 的 code 也不算。"""
    done = resolved_codes(state)
    return [
        item for item in state.get("blockers", [])
        if not item.startswith("ambiguity:") and item not in done
    ]


def pending_questions(state: dict) -> list[str]:
    return [item for item in state.get("blockers", []) if item.startswith("ambiguity:")]


RESOLVABLE_MODEL_CODES = ("model:empty_summary", "model:length_truncated")


def active_blockers(state: dict) -> list[str]:
    """当前仍生效的 blocker（旧存档没有 blocker_history，这里天然兼容）。"""
    return [str(item) for item in (state.get("blockers") or [])]


def blocker_history(state: dict) -> list[dict]:
    """已解决的 blocker 记录：{code, resolved, resolved_at, resolved_reason}。

    旧存档没有这个键 → 返回空列表（缺省当作没有历史）。
    """
    out: list[dict] = []
    for item in state.get("blocker_history") or []:
        if isinstance(item, dict):
            record = dict(item)
            record.setdefault("resolved", False)
            out.append(record)
    return out


def resolve_model_blockers(state: dict, now: str, reason: str) -> tuple[list[str], list[dict]]:
    """把同节点残留的 model:* 兜底 blocker 标为 resolved（不删历史）。"""
    history = blocker_history(state)
    active: list[str] = []
    for code in active_blockers(state):
        if code in RESOLVABLE_MODEL_CODES:
            history.append({
                "code": code,
                "node": "write_report",
                "resolved": True,
                "resolved_at": now,
                "resolved_reason": reason,
            })
        else:
            active.append(code)
    return active, history


def is_blocked(state: dict) -> bool:
    stage_runtime = state.get("stage_runtime") or {}
    if stage_runtime.get("status") == "blocked":
        return True
    return bool(blocked_reasons(state))

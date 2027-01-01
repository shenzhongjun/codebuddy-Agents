"""图状态字段定义（P2：state v3）。

P0 只定义字段、不写；P1 起节点才往里写。v3 与 v2 的差别（见 docs/p2-acceptance.md）：

新增（只加不删）：`audit_runs`、`rework`、`rework_history`、`final_audit`；
`stage_runtime.status` 多一个取值 `audited`；`report_paths` 多几种键
（`executor:<stage>:r<n>` / `audit:step:<stage>:r<n>` / `audit:final:r<n>`）。

v2 与 v1 的差别（见 docs/p1-acceptance.md）：

新增：`run`、`provenance.capabilities_sha256`、`stage_runtime`、`handoff_checks`、
`artifacts`、`model_calls`、`report_paths`、`shell_log`、`blockers`。

硬规则（由 `check_state` 在每次节点返回后强制）：
- 单个字段序列化后 > 16KiB 即失败（大块正文一律落盘，state 只留路径 + 哈希 + 前 40 行）；
- 禁存 key、prompt 全文、模型响应全文；节点只存 `prompt_hash` / `response_sha256`；
- `executor_claims` 在 validate_handoff 时不得为空（由节点负责，状态层只提供字段）。

v1 存档不迁移：`ensure_supported_version` 遇到 v1 直接报错，要求用户按提示备份重建。
v2 存档允许读（缺 v3 字段按默认值补），但写入一律按 v3。
"""

from __future__ import annotations

import json
import operator
import os
from typing import Annotated, Any, Literal, TypedDict

STATE_VERSION = 3
# 能读的最老存档版本：v2 缺 v3 字段，读时补默认；v1 直接拒
MIN_SUPPORTED_VERSION = 2
MAX_FIELD_BYTES = 16 * 1024
MAX_STAGES = 8
MAX_REWORK = 2
RECURSION_LIMIT = 80
SHELL_STDOUT_TAIL_LINES = 40
SHELL_STDOUT_INLINE_BYTES = 8 * 1024


def _env_int(name: str, default: int) -> int:
    """读环境变量里的整数；缺省或写坏都用默认值（写坏不该让整个包 import 崩）。"""
    try:
        return int(os.environ.get(name, str(default)))
    except ValueError:
        return default


# 轮数上限默认值不变，真跑沙箱时用环境变量收紧（M0/M1 省 token 的护栏）
EXECUTOR_MAX_TURNS = _env_int("BIOINFO_TEAM_EXECUTOR_MAX_TURNS", 8)
AUDIT_MAX_TURNS = _env_int("BIOINFO_TEAM_AUDIT_MAX_TURNS", 8)


def max_stages_limit() -> int:
    """本进程允许的最大阶段数（默认 8，可用 BIOINFO_TEAM_MAX_STAGES 收紧到 1..8）。"""
    return max(1, min(_env_int("BIOINFO_TEAM_MAX_STAGES", MAX_STAGES), MAX_STAGES))


PROJECT_TYPES = ("gwas", "methylation", "support")
PROJECT_TYPE = Literal["gwas", "methylation", "support"]
STAGE_STATUSES = ("running", "done", "audited", "blocked", "rework")
AUDIT_FAMILIES = ("step", "final")
AUDIT_VERDICTS = ("通过", "偏差", "打回", "升级")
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
    # 主库"这一轮的实例号"（P2 整改二 / NF-1）：审核结论只在实例号一致时复用
    instance: str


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
    status: Literal["running", "done", "audited", "blocked", "rework"]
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


class AuditRun(TypedDict):
    """一次审核的台账条目（state 里只存路径 + 哈希，不存 prompt 全文与自由文本）。"""

    run_id: str  # 父图 thread（`proj:<名>` 或 `proj:<名>#<n>`）：--new-run 后不复用旧审核
    family: str  # step | final
    stage_id: str
    round: int
    thread_id: str
    verdict: str
    report_path: str
    prompt_hash: str
    brief_path: str
    brief_sha256: str
    checkpoint_id: str


class Gate(TypedDict):
    gate_id: str
    stage_id: str
    kind: str
    question: str
    evidence: str
    options: list[dict[str, str]]
    recommendation: str
    asked_at: str
    # M2-lite：answer 存规范化后的用户决定（approve / reject / revise），未答复为 None
    answer: str | None
    answered_at: str | None
    checkpoint_id: str | None
    # 补充说明（长说明落盘到 supervisor/门禁-<kind>.md，这里截断保存，守 16KiB 上限）
    rationale: str
    # 同一 gate_id 第几次提问（revise 未清完剩余歧义再回来时递增）
    round: int


class Rework(TypedDict):
    stage_id: str
    count: int
    scope: list[str]
    family: str  # step | final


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


def merge_audit_runs(left: list[AuditRun], right: list[AuditRun]) -> list[AuditRun]:
    """按 (run_id, family, stage_id, round) 去重追加：同一轮审核只留一条（重入/续跑不重复记账）。"""
    merged: dict[tuple[str, str, str, int], AuditRun] = {}
    order: list[tuple[str, str, str, int]] = []
    for item in list(left or []) + list(right or []):
        key = (
            str(item.get("run_id", "")),
            str(item.get("family", "")),
            str(item.get("stage_id", "")),
            int(item.get("round", 0) or 0),
        )
        if key not in merged:
            order.append(key)
        merged[key] = item
    return [merged[key] for key in order]


def merge_rework_history(left: list[dict], right: list[dict]) -> list[dict]:
    """返工台账去重追加（同 family+stage+count 只留一条）。"""
    merged: dict[tuple[str, str, int], dict] = {}
    order: list[tuple[str, str, int]] = []
    for item in list(left or []) + list(right or []):
        key = (
            str(item.get("family", "")),
            str(item.get("stage_id", "")),
            int(item.get("count", 0) or 0),
        )
        if key not in merged:
            order.append(key)
        merged[key] = item
    return [merged[key] for key in order]


# --------------------------------------------------------------------------- 主状态


class ProjectState(TypedDict, total=False):
    """主图状态 v3。thread_id = `proj:<项目名>`（`--new-run` 见 runtime.checkpointer）。"""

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
    # 审核库与主库台账的一致性标记：ok / missing（台账有、审核库没有）/ reaudited（已重审补回）
    audit_state: str
    # v3：审核台账（只追加）、当前返工口径（覆盖写）、返工历史（只追加）、终审结论（首次填）
    audit_runs: Annotated[list[AuditRun], merge_audit_runs]
    rework: Rework
    rework_history: Annotated[list[dict], merge_rework_history]
    final_audit: FinalAudit
    step_audits: list[StepAudit]  # P1 遗留字段，P2 起用 audit_runs，不再写
    gates: list[Gate]  # M2-lite：人工门禁记录（节点内按 gate_id 合并，重复 gate_id 不叠加）
    jobs: list[dict[str, Any]]  # M3 pilot：SLURM 投递/等待台账（job_id、job_name、script、state、exit_code）
    # 待处理的显式门禁请求（如 kind="疑点"）；对应门禁消费后从该列表移除
    gate_requests: list[dict[str, Any]]


class StepAuditState(TypedDict, total=False):
    """逐步审核子图状态（刻意极简：装不下执行体解释）。

    铁律 1：子图 invoke 只传 `{"brief": ...}`；其余字段全部由框架节点自己写。
    """

    brief: AuditBrief
    family: str
    stage_id: str
    round: int
    findings: list[str]
    findings_dropped: int  # 模型 findings 因超上限被丢掉的条数（diff 硬伤不占这个名额）
    evidence: list[str]
    blocked_reads: list[str]
    verdict: str
    prompt_hash: str
    response_sha256: str
    report_path: str  # 框架预分配，不由 LLM 命名
    brief_path: str
    brief_sha256: str
    # 复用判定用的身份（NF-1）：父图 run 命名空间 + 主库这一轮的实例号
    run_id: str
    main_instance: str


class FinalAuditState(StepAuditState, total=False):
    """终审子图状态：多给清单级 diff 与需求矩阵，仍不含 executor_claims。"""

    deliverable_diff: dict[str, list[str]]
    receipt_check: dict[str, bool]
    numbers: dict[str, Any]
    requirement_matrix: list[dict[str, str]]
    target_stage: str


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
    """v1 存档不迁移：明确报错并给出两步命令（备份 + 重建），绝不自动删库。

    v2 允许读：缺的 v3 字段由节点按默认值补（`audit_runs`/`rework`/`rework_history` 缺失即空）。
    """
    if found is None:
        return
    if MIN_SUPPORTED_VERSION <= int(found) <= STATE_VERSION:
        return
    raise StateContractError(
        f"存档版本不兼容：库里 state_version={found}，当前代码支持 "
        f"{MIN_SUPPORTED_VERSION}..{STATE_VERSION}。旧版本不做迁移。两步处理：\n"
        f"  1) 备份：mv <state_dir>/checkpoints.sqlite <state_dir>/checkpoints.sqlite.v{found}.bak\n"
        f"     审核库 <state_dir>/checkpoints_audit.sqlite 必须与主库一起备份/重建：\n"
        f"     只挪主库会让审核台账变成 stale，复跑时会被判为「明确失败」，不会静默复用旧结论\n"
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
    """仍未答复的歧义问题（已被门禁/人工答复标 resolved 的不再算待确认）。"""
    done = resolved_codes(state)
    return [
        item for item in state.get("blockers", [])
        if item.startswith("ambiguity:") and item not in done
    ]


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

"""图状态字段定义（P0 只定义，不接任何节点）。

对应《LangGraph移植方案》§3.2：主图 ProjectState、审核子图 StepAuditState、终审子图 FinalAuditState。
P0 阶段只把"契约"写死，P1 起节点才往这些字段里写。

合并规则（reducer）说明——P0 只用注释表达，避免依赖 langgraph：
- 追加类（list）：`executor_claims`、`step_audits`、`gates`、`artifacts`、`todos`、`incidents_checked`；
- 覆盖类（标量/字典）：`plan.cursor`、`rework`、`final_audit`、`provenance`；
- 消息类：`supervisor_messages`（仅用户 ↔ 主管一条线，用 add_messages 语义）。
P1 实现时把注释换成 `Annotated[..., operator.add]` / `Annotated[..., add_messages]`。

独立性要求（P0 就固定下来，后面不许放宽）：
- `StepAuditState` 里**没有** `executor_claims` 这一格，也不允许后续添加；
- `FinalAuditState` 有需求原文与参考项目路径，同样**没有** `executor_claims`；
- 审核结果只以 AuditResult 的形态回父图，不回传审核员的过程自由文本。
"""

from __future__ import annotations

from typing import Any, Literal, TypedDict

STATE_VERSION = 1
PROJECT_TYPES = ("gwas", "methylation", "somatic", "support")
PROJECT_TYPE = Literal["gwas", "methylation", "somatic", "support"]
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


class ProjectIdentity(TypedDict):
    name: str
    root: str
    type: PROJECT_TYPE


class Provenance(TypedDict):
    """每次运行记录"规则版本"，CLI 版没有这一层。"""

    repo_commit: str | None
    prompt_bundle_hash: str
    model_map: dict[str, str]
    graph_version: str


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


class StepAudit(TypedDict):
    stage_id: str
    round: int
    verdict: str
    findings: list[str]
    evidence: list[str]
    report_path: str
    audit_thread_id: str
    prompt_hash: str


class DeliverableDiff(TypedDict):
    missing: list[str]
    extra: list[str]


class FinalAudit(TypedDict):
    receipt_check: dict[str, bool]
    deliverable_diff: DeliverableDiff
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


class Artifact(TypedDict):
    path: str
    sha256: str
    size: int
    produced_by: str
    kind: Literal["交付", "过程物", "报告"]


class Todo(TypedDict):
    id: str
    stage_id: str
    status: str


class IncidentCheck(TypedDict):
    id: str
    checkpoint_result: str


class Rework(TypedDict):
    stage_id: str
    count: int
    scope: list[str]


class ProjectState(TypedDict, total=False):
    """主图状态。thread_id = <项目名>。"""

    project: ProjectIdentity
    provenance: Provenance
    requirement: Requirement
    plan: Plan
    executor_claims: dict[str, ExecutorClaim]  # 永不进入审核投影
    step_audits: list[StepAudit]
    final_audit: FinalAudit
    gates: list[Gate]
    artifacts: list[Artifact]
    todos: list[Todo]
    incidents_checked: list[IncidentCheck]
    rework: Rework
    supervisor_messages: list[Any]


class AuditBrief(TypedDict):
    """协议 §2「派发三样」——审核子图的唯一合法输入。"""

    baseline_paths: list[str]
    target_dir: str
    step_checklist: list[str]
    project_type: PROJECT_TYPE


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

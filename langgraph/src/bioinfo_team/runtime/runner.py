"""运行上下文与 CLI 后端：一次 run / resume / status 的全部装配工作。

分工：
- `RunContext`：本次运行需要的一切（项目、模型、剧本、状态目录、手册根、force、崩溃注入、
  bundle 缓存）。节点只拿到这个对象，不自己读环境变量、不自己拼 prompt。
- `execute()`：开存档 → 编译图 → 判断"新跑还是续跑" → invoke → 结束判定（退出码 0/1）。
- `status_dict()`：只读，不需要模型配置（用未绑定上下文编译图，只取 checkpoint 里的 state）。

退出码：0 = 真做完；1 = 阻断/失败；2 = 用法或配置问题（缺 provider/model/key、剧本缺格等）。
"""

from __future__ import annotations

import hashlib
import os
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..graph import main as graph_main
from ..graph import registry as graph_registry
from ..models import registry as model_registry
from ..models.base import ModelConfigError, ModelError
from ..prompts import assemble as assembler
from ..tools import registry as tools_registry
from . import checkpointer
from . import state as state_mod
from .state import (
    RECURSION_LIMIT,
    blocked_reasons,
    is_blocked,
    pending_questions,
)

ROLES = ("supervisor", "executor", "audit-step", "audit-final")
MAX_STATUS_STAGES = 12


class UsageError(RuntimeError):
    """参数用法错误 → 退出码 2。"""

    exit_code = 2


def _load_refs(refs_path: str | Path | None, project_root: Path) -> list[str] | None:
    """读候选参考文件清单（每行一个相对路径，# 开头为注释），并校验必须落在项目根内。"""
    if not refs_path:
        return None
    path = Path(refs_path).expanduser()
    if not path.is_file():
        raise UsageError(f"参考清单不存在：{path}")
    refs: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        item = line.strip()
        if not item or item.startswith("#"):
            continue
        candidate = (project_root / item).resolve()
        try:
            candidate.relative_to(project_root)
        except ValueError as exc:
            raise UsageError(f"参考清单里的路径越出项目根：{item}") from exc
        refs.append(item)
    return refs


@dataclass
class RunContext:
    project_root: Path | None = None
    project_name: str = ""
    project_type: str = ""
    provider: str = ""
    fake_now: str = ""
    state_dir: Path | None = None
    repo_root: Path | None = None
    manifest_path: Path | None = None
    model: Any = None
    mode: str = "fresh"
    force: bool = False
    crash_after: str | None = None
    current_stage: str = ""
    current_round: int = 1
    # 当前主图 thread（`proj:<名>` 或 `proj:<名>#<n>`）：审核 thread 的命名空间由它推导
    parent_thread: str = ""
    # run 序号（1 = 首轮，2 = 第一次 --new-run）：报告文件名按它加后缀，互不覆盖（NF-2）
    run_no: int = 1
    # 主库身份令牌：主库重建后会变，用来判定审核库里的结论是否 stale（NF-1）
    run_instance: str = ""
    candidate_refs: list[str] | None = None
    executor_fixed: bool = False
    executor_profile: str = "executor"
    pilot_config: Any = None
    json_retries: int = 1
    # P2：参考项目目录（终审的期望交付清单来源）与 [audit] 配置
    reference_dir: str = ""
    audit_deliverable_dir: str = "deliverable"
    audit_max_step_rework: int = 2
    audit_max_final_rework: int = 2
    audit_findings_limit: int = 20
    audit_report_max_kb: int = 64
    counters: dict[str, int] = field(default_factory=dict)
    _bundles: dict[str, Any] = field(default_factory=dict)
    _bound: bool = True

    # ------------------------------------------------------------------ 工厂

    @classmethod
    def unbound(cls) -> "RunContext":
        """只够"看图 / 读存档"的上下文：任何真正跑节点的动作都会明确报错。"""
        return cls(_bound=False)

    @classmethod
    def build(
        cls,
        *,
        project_root: str | Path,
        project_name: str,
        project_type: str,
        provider: str | None,
        script_path: str | None,
        state_dir: str | Path,
        repo_root: str | Path,
        manifest_path: str | Path | None,
        mode: str,
        force: bool,
        crash_after: str | None,
        refs_path: str | Path | None = None,
        executor_fixed: bool | None = None,
        reference_dir: str | Path | None = None,
        audit_settings: dict[str, Any] | None = None,
        pilot_config_path: str | Path | None = None,
    ) -> "RunContext":
        import tomllib as _tomllib

        from ..policy import pilot as pilot_mod

        root = Path(project_root).expanduser().resolve()
        if not root.is_dir():
            raise UsageError(f"项目根不存在或不是目录：{root}")
        pilot_cfg = None
        pilot_path = pilot_mod.resolve_pilot_config_path(pilot_config_path)
        if pilot_path is not None:
            if not pilot_path.is_file():
                raise UsageError(f"pilot 配置文件不存在：{pilot_path}")
            try:
                pilot_cfg = pilot_mod.load_pilot_config(pilot_path)
            except (ValueError, KeyError) as exc:
                raise UsageError(f"pilot 配置无效：{exc}") from exc

        resolved_manifest = Path(manifest_path).expanduser() if manifest_path else None
        manifest_tools_profile = "executor"
        if resolved_manifest is not None and resolved_manifest.is_file():
            try:
                manifest_data = _tomllib.loads(resolved_manifest.read_bytes().decode("utf-8"))
                manifest_tools_profile = str(
                    ((manifest_data.get("roles") or {}).get("executor") or {}).get("tools_profile") or "executor"
                )
            except Exception:
                manifest_tools_profile = "executor"
        env_exec_profile = os.environ.get("BIOINFO_TEAM_EXECUTOR_PROFILE", "").strip()
        executor_profile = "executor_pilot" if pilot_cfg is not None else (env_exec_profile or manifest_tools_profile)

        resolved = model_registry.resolve_model(provider, script_path=script_path)
        model = resolved.build()  # mock 缺剧本/假钟、真 provider 缺 model/key 都在这里报
        # M0 起放开真模型：原来的"P2 不接真审核"总闸已移除。
        # 成本总闸改由持久化 token 总账（models/token_ledger.py，20M 硬上限）负责，
        # 调用次数闸与单进程 token 帽只作防失控护栏。
        refs = _load_refs(refs_path, root)
        audit = dict(audit_settings or {})
        reference = str(reference_dir or audit.get("reference_root") or "").strip()
        fixed_env = os.environ.get("BIOINFO_TEAM_EXECUTOR_FIXED", "")
        fixed = (resolved.provider != model_registry.MOCK_PROVIDER) if executor_fixed is None else bool(executor_fixed)
        if fixed_env:
            fixed = fixed_env not in ("0", "false", "no")
        elif pilot_cfg is not None:
            fixed = False
        deliverable_dir = pilot_cfg.deliverable_dir if pilot_cfg is not None else str(audit.get("deliverable_dir", "deliverable") or "deliverable")
        return cls(
            project_root=root,
            project_name=project_name,
            project_type=project_type,
            provider=resolved.provider,
            fake_now=resolved.fake_now,
            state_dir=Path(state_dir).expanduser(),
            repo_root=Path(repo_root).expanduser().resolve(),
            manifest_path=resolved_manifest,
            model=model,
            mode=mode,
            force=force,
            crash_after=crash_after,
            candidate_refs=refs,
            executor_fixed=fixed,
            executor_profile=executor_profile,
            pilot_config=pilot_cfg,
            reference_dir=str(Path(reference).expanduser().resolve()) if reference else "",
            audit_deliverable_dir=deliverable_dir,
            audit_max_step_rework=int(audit.get("max_step_rework", 2) or 2),
            audit_max_final_rework=int(audit.get("max_final_rework", 2) or 2),
            audit_findings_limit=int(audit.get("findings_limit", 20) or 20),
            audit_report_max_kb=int(audit.get("report_max_kb", 64) or 64),
        )

    # ------------------------------------------------------------------ 断言

    def _require_bound(self) -> None:
        if not self._bound:
            raise UsageError(
                "未绑定运行上下文：这里只支持看图/读存档。"
                "要真正跑流程请用 `bioinfo-team run ...` 或 `bioinfo-team resume ...`。"
            )

    @property
    def graph_version(self) -> str:
        return graph_registry.GRAPH_VERSION

    def bump(self, name: str) -> int:
        self.counters[name] = self.counters.get(name, 0) + 1
        return self.counters[name]

    # ------------------------------------------------------------------ 手册

    def bundle(self, role: str):
        self._require_bound()
        if role not in self._bundles:
            self._bundles[role] = assembler.assemble(
                role,
                self.project_type,
                repo_root=self.repo_root,
                manifest_path=self.manifest_path,
            )
        return self._bundles[role]

    def system_prompt(self, role: str) -> str:
        """节点取 system prompt 的唯一入口（铁律 1：只来自装配器）。"""
        return self.bundle(role).bundle_text

    def bundle_brief(self, name: str):
        """裁剪档 bundle（清单 `[briefs.<name>]` 驱动），同样只来自装配器。"""
        self._require_bound()
        key = f"brief:{name}"
        if key not in self._bundles:
            self._bundles[key] = assembler.assemble_brief(
                name,
                self.project_type,
                repo_root=self.repo_root,
                manifest_path=self.manifest_path,
            )
        return self._bundles[key]

    def system_prompt_brief(self, name: str) -> str:
        return self.bundle_brief(name).bundle_text

    def warm_bundles(self) -> list[str]:
        """四个角色的 bundle 全部落盘到 `<state_dir>/prompts/<hash>/`，返回哈希清单。"""
        hashes: list[str] = []
        for role in ROLES:
            bundle = self.bundle(role)
            assembler.write_bundle(bundle, self.state_dir)
            hashes.append(bundle.hash)
        return hashes

    def bundle_set_hash(self) -> str:
        entries = [f"{role}\x00{self.project_type}\x00{self.bundle(role).hash}" for role in ROLES]
        return hashlib.sha256("\n".join(sorted(entries)).encode("utf-8")).hexdigest()

    def provenance(self) -> dict[str, Any]:
        from ..prompts.hashing import repo_commit

        capabilities, capabilities_sha = tools_registry.load_capabilities()
        return {
            "repo_commit": repo_commit(self.repo_root),
            "prompt_bundle_hash": self.bundle_set_hash(),
            "model_map": model_registry.model_map(self.provider),
            "graph_version": graph_registry.GRAPH_VERSION,
            "capabilities_sha256": capabilities_sha,
        }


@dataclass
class RunResult:
    exit_code: int
    thread_id: str
    state: dict[str, Any] = field(default_factory=dict)
    blocked: bool = False
    message: str = ""
    llm_calls: list[dict[str, Any]] = field(default_factory=list)
    llm_budget: int = 0
    awaiting_gate: bool = False
    pending_gate: dict[str, Any] | None = None


def _llm_calls(ctx: RunContext) -> list[dict[str, Any]]:
    calls = getattr(ctx.model, "calls", None)
    return list(calls) if isinstance(calls, list) else []


def _attach_llm(ctx: RunContext, result: RunResult) -> RunResult:
    result.llm_calls = _llm_calls(ctx)
    result.llm_budget = int(getattr(ctx.model, "budget", 0) or 0)
    return result


def _config(thread_id: str) -> dict[str, Any]:
    return {"configurable": {"thread_id": thread_id}, "recursion_limit": RECURSION_LIMIT}


def _result_from_state(thread_id: str, values: dict[str, Any], message: str = "") -> RunResult:
    blocked = is_blocked(values)
    return RunResult(
        exit_code=1 if blocked else 0,
        thread_id=thread_id,
        state=values,
        blocked=blocked,
        message=message,
    )


EXIT_GATE_PAUSED = 3


def is_finished(values: dict[str, Any] | None) -> bool:
    """是否走到终点节点（write_report 或 mark_blocked 写出的工作报告都在 `report_paths`）。

    注意：`mark_blocked` 也会写 `report_paths["工作报告"]`，所以“已完成”与“业务阻断收工”
    要再用 `is_blocked` / `final_verdict` / 报告路径区分；门禁 interrupt 暂停时不写工作报告，
    且 checkpoint 的 `snapshot.interrupts` 非空（见 `_interrupt_payloads`）。
    """
    return "工作报告" in ((values or {}).get("report_paths") or {})


def _terminal_blocked(values: dict[str, Any]) -> bool:
    """走到了终点（有工作报告）但属于业务阻断/失败收工，而不是正常完成。"""
    if not is_finished(values):
        return False
    report = str(((values.get("report_paths") or {}).get("工作报告")) or "")
    if "工作报告-未完成" in report:
        return True
    runtime = values.get("stage_runtime") or {}
    return bool(is_blocked(values)) and runtime.get("status") == "blocked"


def _interrupt_payloads(snapshot: Any) -> list[dict[str, Any]]:
    payloads: list[dict[str, Any]] = []
    for item in (getattr(snapshot, "interrupts", None) or ()):
        value = getattr(item, "value", item)
        if isinstance(value, dict):
            payloads.append(dict(value))
        else:
            payloads.append({"question": str(value)})
    return payloads


def _gate_paused_result(thread_id: str, final: dict[str, Any], payloads: list[dict[str, Any]]) -> RunResult:
    first = payloads[0] if payloads else {}
    kind = str(first.get("kind") or "人工门禁")
    return RunResult(
        exit_code=EXIT_GATE_PAUSED,
        thread_id=thread_id,
        state=final,
        blocked=False,
        awaiting_gate=True,
        pending_gate=first or None,
        message=(
            f"已在人工门禁（{kind}）暂停，等待用户放行；"
            f"请用 `resume --project <名> --decision approve|reject|revise [--rationale ...] [--answer 项=值]` 续跑"
        ),
    )


def execute(
    ctx: RunContext,
    *,
    thread_id: str,
    resume: bool,
    redo_report: bool = False,
    gate_answer: dict[str, Any] | None = None,
) -> RunResult:
    """跑（或续跑）主图。所有失败都转成明确退出码，不吞异常。

    - 人工门禁暂停（checkpoint 有 interrupts）时：普通 `resume`（不带 gate_answer）拒绝放行（退出码 2）；
      带 `gate_answer` 时用 `Command(resume=...)` 从门禁节点恢复；不在门禁暂停时给 gate_answer 也拒绝（退出码 2）。
    - 基础设施异常（如 TransientModelError）在节点边界抛出 → 退出码 1、保留 checkpoint，普通 resume 可续跑。
    - 业务阻断（mark_blocked 已写 `工作报告-未完成.md`）到达终点：普通 `resume` 返回退出码 1，不伪装成已完成。
    """
    from langgraph.types import Command

    from ..nodes.gate import normalize_gate_answer

    norm_answer: dict[str, Any] | None = None
    if gate_answer is not None:
        try:
            norm_answer = normalize_gate_answer(gate_answer)
        except ValueError as exc:
            return RunResult(2, thread_id, message=f"门禁答复不合法：{exc}")

    try:
        store = checkpointer.open_store(ctx.state_dir)
    except checkpointer.CheckpointError as exc:
        return RunResult(exit_code=1, thread_id=thread_id, message=str(exc))

    try:
        graph = graph_main.build_graph(ctx=ctx, checkpointer=store.saver)
        config = _config(thread_id)
        snapshot = graph.get_state(config)
        values = dict(snapshot.values or {})
        has_state = bool(values)
        # NF-5：v2/v3 旧存档没有 run.instance —— 生成一次并**立即写回**，后续 resume 复用同一个
        run_info = dict((values or {}).get("run") or {})
        # 注意：update_state 会生成新 checkpoint 并清掉 snapshot.interrupts，
        # 所以门禁挂起期间绝不做迁移写入（M2 起的新门禁 thread 本来就有 run.instance）。
        prior_payloads = _interrupt_payloads(snapshot)
        if has_state and not prior_payloads and not str(run_info.get("instance", "") or ""):
            migrated = uuid.uuid4().hex[:16]
            graph.update_state(config, {"run": {**run_info, "instance": migrated}})
            snapshot = graph.get_state(config)
            values = dict(snapshot.values or {})
        payloads = _interrupt_payloads(snapshot)
        awaiting = bool(payloads)
        finished = is_finished(values) and not awaiting

        invoke_input: Any = None
        if resume:
            if not has_state:
                return RunResult(2, thread_id, message=f"thread {thread_id} 没有存档，无法续跑；先跑 run")
            if awaiting:
                if norm_answer is None:
                    first_kind = str(payloads[0].get("kind") or "人工门禁")
                    return RunResult(
                        2,
                        thread_id,
                        state=values,
                        awaiting_gate=True,
                        pending_gate=payloads[0],
                        message=(
                            f"当前停在人工门禁（{first_kind}），普通 resume 不放行门禁；"
                            f"请明确给 --decision approve|reject|revise（或 --gate-answer JSON）后再续跑"
                        ),
                    )
                invoke_input = Command(resume=norm_answer)
            elif norm_answer is not None:
                return RunResult(
                    2,
                    thread_id,
                    state=values,
                    message="当前不在人工门禁暂停状态，拒绝提交门禁答复（防止把答复误投给异常恢复分支）",
                )
            elif finished and redo_report:
                # 只把"工作报告"这条记录摘掉，让路由器重新走到 write_report；阶段游标不动
                paths = dict((values or {}).get("report_paths") or {})
                paths.pop("工作报告", None)
                # as_node 用 next_stage：它的条件边会重新判成 write_report，于是只重跑这一格
                graph.update_state(config, {"report_paths": paths}, as_node="next_stage")
                ctx.force = True
            elif finished:
                if _terminal_blocked(values):
                    return _result_from_state(
                        thread_id,
                        values,
                        message="该 thread 已因业务阻断到达终点，普通 resume 不绕过业务阻断（请处理阻断原因后 --new-run 新跑）",
                    )
                return _result_from_state(
                    thread_id, values, message="该 thread 已经跑完，无需续跑（要重跑请 --new-run）"
                )
        else:
            if norm_answer is not None:
                return RunResult(2, thread_id, message="run 不支持直接携带门禁答复；门禁暂停后请用 resume")
            if has_state and not finished:
                return RunResult(
                    2,
                    thread_id,
                    message=f"thread {thread_id} 有未完成存档，拒绝新建；请先 `bioinfo-team resume --project {ctx.project_name}`"
                    f"（或加 --new-run 另起一轮）",
                )
            if has_state:
                return RunResult(
                    2,
                    thread_id,
                    message=f"thread {thread_id} 已经跑完；要再跑一轮请加 --new-run",
                )

        # 审核 thread 要带这一步的 run 命名空间（`proj:<名>` 或 `proj:<名>#<n>`），
        # 否则 --new-run 会命中上一轮的审核结果（MF-4）
        ctx.parent_thread = thread_id
        ctx.run_no = checkpointer.run_no_of(thread_id)
        if not ctx.run_instance:
            prior_token = str((values.get("run") or {}).get("instance") or "")
            ctx.run_instance = prior_token or uuid.uuid4().hex[:16]
        try:
            if resume:
                graph.invoke(invoke_input, config)
            else:
                graph.invoke({"blockers": []}, config)
        except ModelConfigError as exc:
            return _attach_llm(ctx, RunResult(2, thread_id, message=str(exc)))
        except ModelError as exc:
            return _attach_llm(ctx, RunResult(1, thread_id, message=f"模型节点失败：{type(exc).__name__}：{exc}"))
        except Exception as exc:  # noqa: BLE001 - 递归超限、存档异常等都要变成可见失败
            name = type(exc).__name__
            if name == "GraphRecursionError":
                return _attach_llm(ctx, RunResult(
                    1,
                    thread_id,
                    message=f"递归步数超过上限 {RECURSION_LIMIT}（graph recursion_limit），已停在当前节点",
                ))
            return _attach_llm(ctx, RunResult(1, thread_id, message=f"{name}：{exc}"))

        final = graph.get_state(config)
        final_values = dict(final.values or {})
        final_payloads = _interrupt_payloads(final)
        if final_payloads:
            result = _gate_paused_result(thread_id, final_values, final_payloads)
            return _attach_llm(ctx, result)
        result = _result_from_state(thread_id, final_values)
        return _attach_llm(ctx, result)
    except checkpointer.CheckpointError as exc:
        return RunResult(1, thread_id, message=str(exc))
    finally:
        store.close()


def resolve_run_thread(
    state_dir: str | Path, project_name: str, new_run: bool, project_root: str | Path | None = None
) -> str:
    """新跑时的 thread_id；run 序号按"存档 + 磁盘上已有 `__run<N>` 产物 + 台账"取 max（NF-7）。

    - 没有 `--new-run` 且首轮存档在 → 沿用 `proj:<名>`（P1 行为不变）；
    - 首轮存档不在（主库被删）但磁盘上已有 `__run<N>` 产物 → 接着 max+1，绝不回到 run1 覆盖旧证据；
    - `--new-run` → 一律 max+1。
    """
    base = checkpointer.main_thread_id(project_name)
    artifact_max = checkpointer.artifact_run_max(project_root) if project_root else 0
    store = checkpointer.open_store(state_dir)
    try:
        threads = checkpointer.list_threads(store.saver)
        has_base = base in threads
        thread_max = checkpointer.next_run_no(threads, project_name) - 1
        if not new_run and has_base:
            return base
        if not has_base and thread_max == 0 and artifact_max == 0:
            return base
        # 线程名里的 `#n` 对应 run_no = n+1，磁盘产物后缀是 `__run<run_no>`
        suffix = max(thread_max + 1, artifact_max)
        return checkpointer.run_thread_id(project_name, suffix)
    finally:
        store.close()


def peek_state(state_dir: str | Path, thread_id: str) -> dict[str, Any]:
    """只读取某个 thread 的最新 state（不需要模型配置）。"""
    store = checkpointer.open_store(state_dir)
    try:
        graph = graph_main.build_graph(ctx=RunContext.unbound(), checkpointer=store.saver)
        snapshot = graph.get_state(_config(thread_id))
        return dict(snapshot.values or {})
    finally:
        store.close()


def find_thread(store: checkpointer.CheckpointStore, project_name: str) -> str | None:
    """默认看**最新一轮**（`#<n>` 最大的那个），不是永远看首轮，免得旧的"已完成"遮住新跑的阻断（NF-2）。"""
    threads = checkpointer.list_threads(store.saver)
    main_id = checkpointer.main_thread_id(project_name)
    candidates = [thread for thread in threads if thread == main_id or thread.startswith(f"{main_id}#")]
    if not candidates:
        return None
    return max(candidates, key=checkpointer.run_no_of)


def status_dict(thread_id: str, *, state_dir: str | Path) -> dict[str, Any]:
    """固定字段的状态快照：只报事实，不给"运行正常"这类结论。"""
    store = checkpointer.open_store(state_dir)
    try:
        graph = graph_main.build_graph(ctx=RunContext.unbound(), checkpointer=store.saver)
        config = _config(thread_id)
        snapshot = graph.get_state(config)
        values = dict(snapshot.values or {})
        gate_payloads = _interrupt_payloads(snapshot)
        checkpoints = checkpointer.count_checkpoints(store.saver, config)
    finally:
        store.close()

    run = values.get("run") or {}
    plan = values.get("plan") or {}
    stages = plan.get("stages") or []
    runtime = values.get("stage_runtime") or {}
    checks = values.get("handoff_checks") or []
    runs = values.get("audit_runs") or []
    audit_db = checkpointer.audit_db_info(state_dir)
    stage_rows = []
    for stage in stages[:MAX_STATUS_STAGES]:
        stage_id = stage.get("stage_id", "")
        latest = next((item for item in reversed(checks) if item.get("stage_id") == stage_id), None)
        stage_runs = [item for item in runs if str(item.get("stage_id")) == stage_id]
        audit_round = max((int(item.get("round", 0) or 0) for item in stage_runs if item.get("family") == "step"), default=0)
        last_verdict = ""
        if stage_runs:
            last_verdict = str(stage_runs[-1].get("verdict", ""))
        audited = any(
            item.get("family") == "step" and str(item.get("verdict")) in ("通过", "偏差")
            for item in stage_runs
        )
        if stage_id == runtime.get("stage_id"):
            status = runtime.get("status", "")
            round_no = runtime.get("round", 0)
        elif latest and latest.get("ok"):
            status, round_no = ("audited" if audited else "done"), latest.get("round", 0)
        else:
            status, round_no = "pending", 0
        stage_rows.append({
            "stage_id": stage_id,
            "status": status,
            "round": round_no,
            "audit_round": audit_round,
            "last_verdict": last_verdict,
        })

    used = max(0, checkpoints - 1)
    metadata = snapshot.metadata or {}
    writes = sorted((metadata.get("writes") or {}).keys())
    awaiting_gate = bool(gate_payloads)
    finished = is_finished(values) and not awaiting_gate
    if awaiting_gate:
        last_node = f"门禁暂停:{gate_payloads[0].get('kind', '')}"
    elif writes:
        last_node = ",".join(writes)
    elif not values:
        last_node = "（无存档）"
    elif finished:
        last_node = "mark_blocked" if (values.get("stage_runtime") or {}).get("status") == "blocked" else "write_report"
    else:
        last_node = f"（未到终点，停在 stage={runtime.get('stage_id') or '计划阶段'}）"

    rework = values.get("rework") or {}
    final_runs = [item for item in runs if str(item.get("family")) == "final"]
    # NF-6：主库台账说要审过，审核库里必须真有那几个 thread，否则标 missing 而不是假装正常
    audit_state = str(values.get("audit_state", "") or "")
    missing_threads = [
        str(item.get("thread_id", ""))
        for item in runs
        if item.get("thread_id") and not checkpointer.audit_thread_present(state_dir, str(item.get("thread_id")))
    ]
    if missing_threads:
        audit_state = "missing"
    return {
        "thread_id": thread_id,
        "run_no": checkpointer.run_no_of(thread_id),
        "has_state": bool(values),
        "finished": finished,
        "awaiting_gate": awaiting_gate,
        "pending_gate": gate_payloads[0] if gate_payloads else None,
        "gates": values.get("gates") or [],
        "mode": run.get("mode", ""),
        "provider": run.get("provider", ""),
        "checkpoints": checkpoints,
        "last_node": last_node,
        "cursor": int(plan.get("cursor", 0)),
        "stages_total": len(stages),
        "stages": stage_rows,
        "report_paths": values.get("report_paths") or {},
        "artifacts": len(values.get("artifacts") or []),
        "model_calls": len(values.get("model_calls") or []),
        "blockers": blocked_reasons(values),
        "blocker_history": state_mod.blocker_history(values),
        "pending_questions": pending_questions(values),
        "blocked": is_blocked(values) if values else False,
        # P2：审核视图（只给证据，不给"审核通过"这类结论）
        "audit_runs": len(runs),
        # 本轮计数（NF-6 附带）：只看 `<本 thread>::` 前缀，不把别的 run 的审核算进来
        "audit_threads": len(checkpointer.audit_threads_for(state_dir, thread_id)),
        "audit_threads_total": int(audit_db.get("threads", 0)),
        "audit_state": audit_state,
        "audit_db_path": audit_db.get("path", ""),
        "audit_db_size": int(audit_db.get("size", 0)),
        "final_verdict": str((values.get("final_audit") or {}).get("verdict", "") or (final_runs[-1].get("verdict") if final_runs else "")),
        "rework_count": int(rework.get("count", 0) or 0),
        "rework_family": str(rework.get("family", "")),
        "recursion_limit": RECURSION_LIMIT,
        "recursion_used": used,
        "recursion_left": max(0, RECURSION_LIMIT - used),
    }


def all_project_threads(state_dir: str | Path) -> list[str]:
    store = checkpointer.open_store(state_dir)
    try:
        return [thread for thread in checkpointer.list_threads(store.saver) if thread.startswith("proj:")]
    finally:
        store.close()

"""审核子图（P2）。

两个子图共用的节点都放这里，`step.py` / `final.py` 只负责接边：

    audit-step : open_brief → inspect → verdict → write_audit_report
    audit-final: open_brief → inspect → diff → verdict → write_audit_report

六条铁律的落地点：
1. `run_audit()` 是进审核图的**唯一入口**，子图 invoke 只传 `{"brief": ...}`；
2. 审核员档案（auditor_base / auditor_final）只有 `fs.list/fs.stat/fs.read`，没有 shell、没有写项目目录；
3. 没有 `--skip-audit`：审核节点在图上，绕不过去；
4. `升级` 由路由变成 blocked + 退出码 1，绝不当通过；
5. 返工范围严格等于该轮 findings（`rework.scope` 直接来自这里）；
6. 任何审核失败（剧本缺格、ModelError、brief 非法）都转成 `audit_failed:<family>:<stage>:<round>` 并 blocked。
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ...audit import brief as brief_mod
from ...audit import diff as diff_mod
from ...audit import independence
from ...audit import verdict as verdict_mod
from ...models.base import ModelError, TransientModelError
from ...nodes import model_json_turn, model_turn, tool_exchange_messages, tool_result_text
from ...policy import paths as path_policy
from ...runtime import checkpointer, projection
from ...runtime.state import AUDIT_MAX_TURNS, StateContractError, check_state
from ...tools import registry as tools_registry
from ...tools import reports as reports_tool

SLOT = {"step": "audit-step", "final": "audit-final"}
PROFILE = {"step": "auditor_base", "final": "auditor_final"}
MAX_EVIDENCE = 40
MAX_CLAIM_PATHS = 20


class AuditFailure(RuntimeError):
    """审核失败（不是"打回"，是审核本身没跑成）。code 里带 family/stage/round，便于定位。"""

    def __init__(self, family: str, stage_id: str, round_no: int, detail: str) -> None:
        self.family = family
        self.stage_id = stage_id
        self.round_no = int(round_no)
        self.detail = detail
        self.code = f"audit_failed:{family}:{stage_id or 'all'}:{self.round_no}"
        super().__init__(f"{self.code}｜{detail}")


@dataclass
class AuditContext:
    """一次审核需要的全部固定信息（父图节点在外面算好，子图节点只读它，不读主 state）。"""

    family: str
    ctx: Any  # runtime.runner.RunContext
    stage_id: str
    round_no: int
    parent_thread: str = ""
    run_no: int = 1
    deliverable_dir: str = "deliverable"
    findings_limit: int = 20
    report_max_kb: int = 64
    # 终审专用（清单级）
    expected_artifacts: list[str] = field(default_factory=list)
    reference_dir: str = ""
    claim_paths: list[str] = field(default_factory=list)
    requirement_items: list[dict[str, Any]] = field(default_factory=list)
    audit_report_paths: list[str] = field(default_factory=list)

    @property
    def slot(self) -> str:
        return SLOT[self.family]

    @property
    def profile(self) -> str:
        return PROFILE[self.family]

    @property
    def report_path(self) -> str:
        """框架预分配的报告路径；第 2 轮及以后的 run 带 `__run<n>` 后缀，不覆盖上一轮（NF-2）。"""
        if self.family == "step":
            return path_policy.audit_step_report_path(self.stage_id, self.round_no, self.run_no)
        return path_policy.audit_final_report_path(self.round_no, self.run_no)

    @property
    def brief_path(self) -> str:
        return brief_mod.snapshot_path(self.family, self.stage_id, self.round_no)


# --------------------------------------------------------------------------- 节点


def bind(fn, cfg: AuditContext):
    """把 cfg 绑进节点，并做与主图一致的状态契约校验（单字段 16KiB、无禁用键）。

    节点只吃 state（不要 config 形参）：审核子图不需要 config，省掉 langgraph 的类型告警。
    """

    def node(state: dict[str, Any]) -> dict[str, Any]:
        update = fn(state, cfg) or {}
        merged = dict(state)
        merged.update(update)
        check_state(merged)
        return update

    node.__name__ = getattr(fn, "__name__", "audit_node")
    return node


def open_brief(state: dict[str, Any], cfg: AuditContext) -> dict[str, Any]:
    """确定性：校验四键 → 落盘快照 → 预分配报告路径。模型不参与。"""
    normalized = brief_mod.normalize(state.get("brief") or {}, root=cfg.ctx.project_root)
    rel, _file_sha = brief_mod.write_snapshot(
        cfg.ctx.project_root,
        normalized,
        family=cfg.family,
        stage_id=cfg.stage_id,
        round_no=cfg.round_no,
        run_no=cfg.run_no,
    )
    return {
        "brief": normalized,
        "family": cfg.family,
        "stage_id": cfg.stage_id,
        "round": cfg.round_no,
        "report_path": cfg.report_path,
        "brief_path": rel,
        # 台账用的指纹：对"规范化后的四键"算 sha256（和主图复用判定同一个函数）
        "brief_sha256": brief_mod.sha256_of(normalized),
        # 主库身份：主库被挪走/重建后 token 会变，审核结论一律作废（NF-1）
        "main_instance": str(getattr(cfg.ctx, "run_instance", "") or ""),
        "run_id": cfg.parent_thread,
        "findings": [],
        "findings_dropped": 0,
        "evidence": [],
        "blocked_reads": [],
    }


def _deterministic_evidence(cfg: AuditContext, brief: dict[str, Any], blocked: list[str]) -> list[str]:
    """框架自己先取一轮证：基线路径逐个 stat、交付目录列一遍。保证"依据"段永不为空。"""
    root = cfg.ctx.project_root
    evidence: list[str] = []
    for rel in list(brief.get("baseline_paths") or [])[:6]:
        decision = independence.check_read(rel, root=root)
        if not decision.allowed:
            blocked.append(f"{rel}（{decision.rule}: {decision.reason}）")
            evidence.append(f"拒绝读取 {rel} → {decision.rule}")
            continue
        result = tools_registry.execute("fs.stat", {"path": decision.path}, cfg.ctx, cfg.profile)
        evidence.append(f"fs.stat {decision.path} → {result.digest()[:160]}")
    listed_decision = independence.check_read(f"{cfg.deliverable_dir}", root=root)
    if listed_decision.allowed:
        listed = tools_registry.execute("fs.list", {"path": listed_decision.path}, cfg.ctx, cfg.profile)
        evidence.append(f"fs.list {listed_decision.path} → {listed.digest()[:160]}")
    else:
        evidence.append(f"交付目录 {cfg.deliverable_dir}/ 不可列：{listed_decision.rule}")
    return evidence


MAX_TOOL_CONTENT = 2000


def evidence_line(name: str, path: str, result: Any) -> str:
    """证据索引里的一条：`fs.read` 额外附上框架算出的机械事实（行数、首行）。

    m0-01～m0-05 反复打回的直接原因：索引里只有 size/sha256，审核模型据此无法独立计数，
    于是判"证据不足"。行数是纯机械量（和 sha256 同级），由框架算；**是否等于检查单口径仍由审核员判断**。
    """
    detail = result.digest()[:160]
    body = result.data.get("content") if isinstance(getattr(result, "data", None), dict) else None
    if name == "fs.read" and body:
        lines = str(body).splitlines()
        first = lines[0][:40].replace("\t", "<TAB>") if lines else ""
        if result.data.get("truncated"):
            detail += f"，已读前 {len(lines)} 行（截断），首行={first!r}"
        else:
            detail += f"，共 {len(lines)} 行，首行={first!r}"
    return f"{name} {path} → {detail}"


def _tool_message(name: str, result: Any) -> str:
    """工具结果回灌给模型：`fs.read` 把正文带进上下文（state 只留路径 + 哈希 + 前 20 行）。"""
    body = result.data.get("content") if isinstance(getattr(result, "data", None), dict) else None
    if body:
        flag = "已截断" if result.data.get("truncated") else "完整"
        digest = str(result.data.get("sha256", ""))[:16]
        return (
            f"工具 {name} 结果：{result.text}\n"
            f"正文（{flag}，整文件 sha256={digest}…，最多 {MAX_TOOL_CONTENT} 字进上下文）：\n"
            f"{str(body)[:MAX_TOOL_CONTENT]}"
        )
    return f"工具 {name} 结果：{result.digest()}"


def inspect(state: dict[str, Any], cfg: AuditContext) -> dict[str, Any]:
    """LLM 节点 + 只读工具（最多 8 轮）：按检查单取证；读黑名单命中即拒并记 blocked_read。"""
    brief = dict(state.get("brief") or {})
    evidence = list(state.get("evidence") or [])
    blocked = list(state.get("blocked_reads") or [])
    evidence.extend(_deterministic_evidence(cfg, brief, blocked))
    initial_evidence_len = len(evidence)

    specs = [
        {"name": spec.id, "description": spec.description, "params": spec.params}
        for spec in tools_registry.tools_for(cfg.profile)
    ]
    calls: list[dict[str, Any]] = []
    transcript: list[dict[str, Any]] = []

    for turn in range(1, AUDIT_MAX_TURNS + 1):
        view = projection.audit_inspect_view(
            brief,
            evidence=evidence,
            blocked_reads=blocked,
            turns_left=AUDIT_MAX_TURNS - turn + 1,
        )
        response, call = model_turn(
            cfg.ctx,
            node=f"audit_{cfg.family}_inspect",
            slot=cfg.slot,
            view=view,
            stage_id=cfg.stage_id if cfg.family == "step" else "",
            round_no=cfg.round_no,
            turn=turn,
            tools=specs,
            extra_messages=transcript,
        )
        calls.append(call)
        if response.raise_kind:
            raise ModelError(f"{response.raise_kind}: {response.raise_detail}")
        if not response.tool_calls:
            if len(evidence) <= initial_evidence_len and turn < AUDIT_MAX_TURNS:
                transcript.append({"role": "assistant", "content": response.text or ""})
                transcript.append({
                    "role": "user",
                    "content": "取证提醒：目前只有框架的 stat/list 记录，还没有你的工具实测结果。请调用 fs.read 或 shell.run 实测检查单条目，不要只输出文字说明。",
                })
                continue
            break

        results_text: list[str] = []
        for item in response.tool_calls:
            name = str(item.get("name", ""))
            args = dict(item.get("args") or {})
            is_shell = name == "shell.run"
            target = str(args.get("cmd" if is_shell else "path", "") or "")
            if is_shell:
                decision = independence.check_audit_shell(target, root=cfg.ctx.project_root)
            else:
                decision = independence.check_read(target, root=cfg.ctx.project_root)
            if not decision.allowed:
                blocked.append(f"{target}（{decision.rule}: {decision.reason}）")
                action = "执行" if is_shell else "读取"
                evidence.append(f"拒绝{action} {target} → 规则 {decision.rule}")
                results_text.append(f"工具 {name} 结果：denied: {decision.reason}（规则 {decision.rule}）")
                continue
            if not is_shell and decision.path and target != decision.path:
                args["path"] = decision.path
            result = tools_registry.execute(name, args, cfg.ctx, cfg.profile)
            evidence.append(evidence_line(name, decision.path or target, result))
            results_text.append(
                tool_result_text(name, result, max_content=MAX_TOOL_CONTENT)
                if is_shell else _tool_message(name, result)
            )
        transcript.extend(tool_exchange_messages(
            response, results_text, id_prefix=f"audit_{cfg.family}_r{cfg.round_no}_t{turn}",
        ))

    return {
        "evidence": evidence[:MAX_EVIDENCE],
        "blocked_reads": blocked[:20],
        "model_calls": calls,
    }


def _pilot_compute_diff(state: dict[str, Any], cfg: AuditContext, pilot_cfg: Any) -> dict[str, Any]:
    """M3 试点终审确定性核对：期望交付逐文件存在/非空 + 基线行数对账 + 回执路径存在。"""
    from ...policy import pilot as pilot_mod

    root = Path(cfg.ctx.project_root).resolve()
    raw_expected: list[str] = []
    for item in (cfg.expected_artifacts or []):
        text = str(item or "").strip().replace("\\", "/")
        if not text or text.startswith(("reports/", "supervisor/")):
            continue
        p = Path(text)
        if p.is_absolute():
            try:
                text = p.resolve().relative_to(root).as_posix()
            except ValueError:
                continue
        if ".." in Path(text).parts:
            continue
        if text not in raw_expected:
            raw_expected.append(text)
    for rel in pilot_cfg.expected_line_map():
        if rel not in raw_expected and not rel.startswith("sample_info.txt"):
            raw_expected.append(rel)

    present: list[str] = []
    missing: list[str] = []
    empty: list[str] = []
    unreadable: list[str] = []
    notes: list[str] = []
    for rel in raw_expected[:diff_mod.MAX_LISTED]:
        target = root / rel
        if not target.exists() or target.is_dir():
            missing.append(rel)
            continue
        try:
            with open(target, "rb") as fh:
                fh.read(1)
            if target.stat().st_size == 0:
                empty.append(rel)
            else:
                present.append(rel)
        except OSError as exc:
            unreadable.append(f"{rel}（{exc}）")

    line_checks: list[dict[str, Any]] = []
    mismatch: list[str] = []
    for rel, exp_lines in pilot_cfg.expected_line_map().items():
        target = root / rel
        if not target.is_file() or target.stat().st_size == 0:
            line_checks.append({"path": rel, "expected_lines": int(exp_lines), "actual_lines": -1, "ok": False})
            if rel not in missing:
                missing.append(rel)
            continue
        try:
            actual_lines = pilot_mod.count_lines(target)
        except OSError:
            actual_lines = -1
        ok = actual_lines == int(exp_lines)
        line_checks.append({"path": rel, "expected_lines": int(exp_lines), "actual_lines": actual_lines, "ok": ok})
        if not ok:
            mismatch.append(f"{rel} 实际 {actual_lines} 行 != 已知正确基线 {exp_lines} 行")

    result = {
        "expected": raw_expected[:diff_mod.MAX_LISTED],
        "actual": present[:diff_mod.MAX_LISTED],
        "missing": missing[:diff_mod.MAX_LISTED],
        "extra": [],
        "empty": empty[:diff_mod.MAX_LISTED],
        "unreadable": unreadable[:diff_mod.MAX_LISTED],
        "mismatch": mismatch[:diff_mod.MAX_LISTED],
        "notes": (notes + ["试点模式：只核对声明的期望交付文件，不对管线自然产出的图表/RData 做 extra 惩罚"])[:diff_mod.MAX_LISTED],
    }

    receipt: dict[str, bool] = {}
    for rel in (cfg.claim_paths or [])[:MAX_CLAIM_PATHS]:
        p = Path(str(rel))
        target = p if p.is_absolute() else (root / p)
        receipt[str(rel)] = target.is_file()

    req_items = (cfg.requirement_items or [])[:30]
    matrix: list[dict[str, str]] = [
        {"key": str(item.get("key", "")), "value": str(item.get("value", "")), "verdict": "由模型结合取证判定", "evidence": path_policy.PLAN_DOC}
        for item in req_items[:12]
    ]
    matched_lines = sum(1 for c in line_checks if c["ok"])
    out_evidence = list(state.get("evidence") or [])
    out_evidence.append(
        f"框架清单级核对：期望非报告交付 {len(raw_expected)} 项、非空落地 {len(present)} 项、缺 {len(missing)} 项、空文件 {len(empty)} 项"
    )
    out_evidence.append(
        f"框架基线行数核对：共 {len(line_checks)} 项，相符 {matched_lines} 项，不符 {len(line_checks) - matched_lines} 项"
    )
    for item in mismatch[:5]:
        out_evidence.append(f"基线不符证据：{item}")
    # 注意：notes 里解释性说明会触发 findings_from 的 notes 分支，试点模式把解释性说明只放 evidence，不放 notes
    result["notes"] = [n for n in notes if n]

    return {
        "deliverable_diff": result,
        "receipt_check": receipt,
        "numbers": {"baseline_line_checks": line_checks, "mismatches": mismatch},
        "requirement_matrix": matrix,
        "evidence": out_evidence[-MAX_EVIDENCE:],
    }


def compute_diff(state: dict[str, Any], cfg: AuditContext) -> dict[str, Any]:
    """终审专用：清单级差异 + 回执核对 + 需求覆盖矩阵（都是确定性计算）。"""
    pilot_cfg = getattr(cfg.ctx, "pilot_config", None)
    if pilot_cfg is not None:
        return _pilot_compute_diff(state, cfg, pilot_cfg)
    del_dir = str(cfg.deliverable_dir or "deliverable").strip("/")
    # deliverable_diff 只统计 deliverable/ 下的交付文件；reports/ 下的阶段报告与审核报告由回执/台账核对，
    # 混入期望清单会造成跨目录计数矛盾（期望项在 reports/ 存在、actual 只数 deliverable/）。
    expected: list[str] = [
        str(item) for item in (cfg.expected_artifacts or [])
        if str(item) == del_dir or str(item).startswith(del_dir + "/")
    ]
    expected.extend(
        diff_mod.expected_from_reference(cfg.reference_dir, deliverable_dir=del_dir)
    )
    result = diff_mod.compare(
        expected,
        cfg.ctx.project_root,
        deliverable_dir=cfg.deliverable_dir,
        check_extra=bool(cfg.reference_dir),
    )

    root = Path(cfg.ctx.project_root)
    receipt: dict[str, bool] = {}
    for rel in cfg.claim_paths[:MAX_CLAIM_PATHS]:
        receipt[rel] = (root / rel).is_file()

    matrix: list[dict[str, str]] = []
    for item in cfg.requirement_items[:12]:
        matrix.append({
            "key": str(item.get("key", "")),
            "value": str(item.get("value", "")),
            "verdict": "未复算（数值重算属 P4）",
            "evidence": path_policy.PLAN_DOC,
        })

    evidence = list(state.get("evidence") or [])
    evidence.append(
        f"deliverable_diff：期望 {len(result['expected'])} 项、实际 {len(result['actual'])} 项、"
        f"缺 {len(result['missing'])} 项、多 {len(result['extra'])} 项、空 {len(result['empty'])} 项"
    )
    if not cfg.reference_dir:
        evidence.append("未提供参考项目（--reference）：本次跳过「多出文件」检查")
    evidence.append(f"receipt_check：{sum(1 for ok in receipt.values() if ok)}/{len(receipt)} 条自述路径存在")
    return {
        "deliverable_diff": result,
        "receipt_check": receipt,
        "requirement_matrix": matrix,
        "evidence": evidence[:MAX_EVIDENCE],
    }


def audit_verdict(state: dict[str, Any], cfg: AuditContext) -> dict[str, Any]:
    """LLM 节点：给结构化结论；清单级硬伤（缺件/多件/空文件）无论模型怎么说都要进 findings。"""
    brief = dict(state.get("brief") or {})
    view = projection.audit_verdict_view(
        brief,
        evidence=list(state.get("evidence") or []),
        blocked_reads=list(state.get("blocked_reads") or []),
        diff=state.get("deliverable_diff") if cfg.family == "final" else None,
        receipt=state.get("receipt_check") if cfg.family == "final" else None,
    )
    payload, calls = model_json_turn(
        cfg.ctx,
        node=f"audit_{cfg.family}_verdict",
        slot=cfg.slot,
        view=view,
        retries=cfg.ctx.json_retries,
        stage_id=cfg.stage_id if cfg.family == "step" else "",
        round_no=cfg.round_no,
    )
    normalized = verdict_mod.normalize(payload, limit=cfg.findings_limit)

    forced: list[str] = []
    if cfg.family == "final":
        forced = diff_mod.findings_from(state.get("deliverable_diff") or {})

    # MF-3：模型 findings 受上限约束（超出的只计数并上报），diff 硬伤**永不截断**
    model_findings = list(normalized["findings"])
    dropped = int(normalized.get("findings_dropped", 0) or 0)
    findings = list(model_findings)
    for item in forced:
        text = item[: verdict_mod.MAX_FINDING_CHARS]
        if text not in findings:
            findings.append(text)

    verdict = normalized["verdict"]
    if forced:
        if cfg.family == "final" and getattr(cfg.ctx, "pilot_config", None) is not None:
            # M3 试点：缺件/0 字节/基线行数不符是硬失败，不允许降级成“偏差”放行
            verdict = "打回"
        elif verdict == "通过":
            # 清单有缺口就不能算通过：降成"偏差"（P2 不因偏差阻断，但必须写进工作报告）
            verdict = "偏差"

    # 报告“依据”只允许真实执行过的工具与框架证据；模型 JSON 里的 evidence 文本可能编造命令，绝不混入。
    evidence = list(state.get("evidence") or [])[:MAX_EVIDENCE]
    last_call = calls[-1] if calls else {}
    return {
        "verdict": verdict,
        "findings": findings,
        "findings_dropped": dropped,
        "evidence": evidence,
        "prompt_hash": last_call.get("prompt_hash", ""),
        "response_sha256": last_call.get("response_sha256", ""),
        "model_calls": calls,
    }


def render_report(cfg: AuditContext, state: dict[str, Any]) -> str:
    """五段式审核报告：结论 / 依据 / findings / 未验证项 / 建议（终审再加两张表）。"""
    brief = dict(state.get("brief") or {})
    verdict = str(state.get("verdict", ""))
    findings = list(state.get("findings") or [])
    evidence = list(state.get("evidence") or [])
    blocked = list(state.get("blocked_reads") or [])

    title = "逐步审核" if cfg.family == "step" else "终审"
    lines = [
        f"# {title}报告：{verdict}",
        "",
        f"- 对象：{cfg.stage_id or '全部阶段'}｜第 {cfg.round_no} 轮",
        f"- 审核档案：{cfg.profile}｜模型槽位：{cfg.slot}",
        f"- 简报快照：{cfg.brief_path}（sha256={str(state.get('brief_sha256', ''))[:16]}…）",
        f"- 简报四键：baseline_paths={len(brief.get('baseline_paths') or [])} 条、"
        f"target_dir={brief.get('target_dir', '')}、"
        f"step_checklist={len(brief.get('step_checklist') or [])} 条、"
        f"project_type={brief.get('project_type', '')}",
        "",
        "## 结论",
        "",
        f"{verdict}（依据 {len(evidence)} 条取证、{len(findings)} 条 findings）",
        "",
        "## 依据",
        "",
    ]
    if evidence:
        lines.extend(f"- {item}" for item in evidence[:24])
    else:
        lines.append("- （无：这是缺陷，审核必须留下取证路径）")

    lines.extend(["", "## findings", ""])
    if findings:
        for index, item in enumerate(findings, 1):
            lines.append(f"{index}. {item}")
    else:
        lines.append("（无）")
    dropped = int(state.get("findings_dropped", 0) or 0)
    if dropped:
        lines.append(
            f"\n（模型 findings 另有 {dropped} 条因超过上限 {cfg.findings_limit} 条未列入；"
            f"清单级硬伤（缺件/多件/空文件）不受上限限制，已全部保留）"
        )
    if len(findings) > cfg.findings_limit:
        lines.append(
            f"\n（本次共 {len(findings)} 条，超出上限 {cfg.findings_limit} 条的是清单级硬伤，按规矩不截断）"
        )

    if cfg.family == "final":
        diff = state.get("deliverable_diff") or {}
        lines.extend(["", "## 交付清单差异", "", "| 类别 | 条目 |", "| --- | --- |"])
        for key, label in (
            ("missing", "缺失"),
            ("extra", "多出"),
            ("empty", "空文件"),
            ("unreadable", "不可读"),
            ("notes", "清单异常"),
        ):
            rows = list(diff.get(key) or [])
            if not rows:
                lines.append(f"| {label} | （无） |")
            for item in rows[:12]:
                lines.append(f"| {label} | {str(item).replace('|', '/')} |")
        receipt = state.get("receipt_check") or {}
        lines.extend([
            "",
            f"回执核对（只验路径存在，不读自述内容）：{sum(1 for ok in receipt.values() if ok)}/{len(receipt)} 条存在",
        ])
        lines.extend(["", "## 需求覆盖矩阵", "", "| 需求 | 取值 | 结论 | 证据 |", "| --- | --- | --- | --- |"])
        matrix = state.get("requirement_matrix") or []
        if matrix:
            for row in matrix:
                lines.append(
                    f"| {row.get('key', '')} | {row.get('value', '')} | "
                    f"{row.get('verdict', '')} | {row.get('evidence', '')} |"
                )
        else:
            lines.append("| （无） | - | - | - |")

    lines.extend(["", "## 未验证项", ""])
    if blocked:
        lines.extend(f"- 读被拒：{item}" for item in blocked[:12])
    else:
        lines.append("- 无读被拒记录")
    if cfg.family == "final":
        lines.append("- 数值未重算（`final_audit.numbers` 保持空对象，属 P4 范围）")
    lines.append("- 审核只做清单与取证核对，不做流程重跑与样本一致性复算")

    lines.extend(["", "## 建议", ""])
    if verdict in ("通过",):
        lines.append("- 可以进入下一阶段；建议保留本次简报快照与取证记录。")
    elif verdict == "偏差":
        lines.append("- 偏差条目已写入工作报告「偏差」节，P2 不阻断；下一期请把偏差纳入门禁。")
    elif verdict == "打回":
        lines.append("- 按 findings 逐条返工后重新提交审核（返工范围严格等于上面 findings）。")
    else:
        lines.append("- 升级：已阻断，需人工裁定后放行（P3 门禁接管）。")
    return "\n".join(lines) + "\n"


def write_audit_report(state: dict[str, Any], cfg: AuditContext) -> dict[str, Any]:
    """确定性：写五段式报告（路径由框架预分配，模型无权命名）。"""
    text = render_report(cfg, state)
    limit = max(1, int(cfg.report_max_kb)) * 1024
    raw = text.encode("utf-8")
    if len(raw) > limit:
        text = text[: limit // 2] + "\n\n（报告超长已截断，完整取证见简报快照与审核库）\n"
    artifact, skipped = reports_tool.write_text(
        cfg.ctx.project_root,
        cfg.report_path,
        text,
        produced_by=f"audit-{cfg.family}",
        kind="报告",
        # 审核报告是框架自己预分配的名字，同一轮重审（比如审核库被删后补审）就该覆盖自己那份；
        # 跨 run 不会撞名（路径已带 __run<n> 后缀）
        force=True,
    )
    return {"report_path": cfg.report_path, "artifact": artifact, "report_skipped": bool(skipped)}


# --------------------------------------------------------------------------- 唯一入口


def _maybe_crash_post(ctx: Any, stage_id: str) -> None:
    """C10 用：审核子图跑完、还没写回父图时崩一次（证明续跑不会重复审核）。"""
    spec = str(getattr(ctx, "crash_after", None) or "")
    if not spec:
        return
    name, _, target = spec.partition(":")
    if name != "audit-post":
        return
    if target and target not in ("*", stage_id):
        return
    sys.stderr.write(
        f"[crash-inject] audit-post:{target or '*'} 之后按 BIOINFO_TEAM_CRASH_AFTER 退出（os._exit(9)）\n"
    )
    sys.stderr.flush()
    os._exit(9)


def _checkpoint_id(snapshot: Any) -> str:
    try:
        return str(((snapshot.config or {}).get("configurable") or {}).get("checkpoint_id", ""))
    except AttributeError:  # pragma: no cover
        return ""


def run_audit(
    family: str,
    brief: dict[str, Any],
    *,
    ctx: Any,
    stage_id: str = "",
    round_no: int = 1,
    expected_artifacts: list[str] | None = None,
    reference_dir: str = "",
    claim_paths: list[str] | None = None,
    requirement_items: list[dict[str, Any]] | None = None,
    audit_report_paths: list[str] | None = None,
) -> dict[str, Any]:
    """进审核图的唯一入口。铁律 1：子图 invoke 只传 `{"brief": ...}`。

    幂等：同 thread 已有完整审核结果（有 verdict）就直接复用之，不重跑、不重复计费。
    """
    from . import final as final_graph
    from . import step as step_graph

    if family not in ("step", "final"):
        raise AuditFailure(family, stage_id, round_no, f"未知审核族 {family!r}")

    cfg = AuditContext(
        family=family,
        ctx=ctx,
        stage_id=stage_id,
        round_no=int(round_no),
        parent_thread=str(getattr(ctx, "parent_thread", "") or ""),
        run_no=int(getattr(ctx, "run_no", 1) or 1),
        deliverable_dir=str(getattr(ctx, "audit_deliverable_dir", "deliverable") or "deliverable"),
        findings_limit=int(getattr(ctx, "audit_findings_limit", 20) or 20),
        report_max_kb=int(getattr(ctx, "audit_report_max_kb", 64) or 64),
        expected_artifacts=list(expected_artifacts or []),
        reference_dir=str(reference_dir or ""),
        claim_paths=list(claim_paths or []),
        requirement_items=list(requirement_items or []),
        audit_report_paths=list(audit_report_paths or []),
    )

    try:
        normalized = brief_mod.normalize(brief, root=ctx.project_root)
    except brief_mod.BriefError as exc:
        raise AuditFailure(family, stage_id, round_no, f"BriefError: {exc}") from exc
    brief_sha = brief_mod.sha256_of(normalized)
    main_instance = str(getattr(ctx, "run_instance", "") or "")

    if family == "step":
        thread_id = checkpointer.audit_step_thread_id(cfg.parent_thread, stage_id, round_no)
    else:
        thread_id = checkpointer.audit_final_thread_id(cfg.parent_thread, round_no)

    store = checkpointer.open_audit_store(ctx.state_dir)
    try:
        builder = step_graph.build_step_graph if family == "step" else final_graph.build_final_graph
        graph = builder(cfg, saver=store.saver)
        config = {
            "configurable": {"thread_id": thread_id},
            "recursion_limit": 40,
        }
        snapshot = graph.get_state(config)
        values = dict(snapshot.values or {})
        if values.get("verdict"):
            # 复用必须同时对上：brief 指纹 + 主库 run 身份 + run 命名空间（NF-1）；
            # 任一不符就作废这条旧存档，真重审，绝不静默拿旧"通过"。
            same = (
                str(values.get("brief_sha256", "")) == brief_sha
                and str(values.get("main_instance", "")) == main_instance
                and str(values.get("run_id", "")) == cfg.parent_thread
            )
            if not same:
                checkpointer.drop_audit_thread(ctx.state_dir, thread_id)
                snapshot = graph.get_state(config)
                values = {}
        reused = bool(values.get("verdict"))
        if not reused:
            # M2-lite：子图上次因传输异常中断时，已有未完成的子图 checkpoint（next 非空、brief 一致），
            # 必须传 None 从挂起节点续跑，而不是重新塞 {"brief": ...} 把 open_brief/inspect 从头再跑一遍。
            pending_next = tuple(snapshot.next or ())
            can_resume_sub = (
                bool(values)
                and bool(pending_next)
                and str(values.get("brief_sha256", "")) == brief_sha
                and str(values.get("main_instance", "") or main_instance) == main_instance
            )
            try:
                if can_resume_sub:
                    graph.invoke(None, config)
                else:
                    graph.invoke({"brief": dict(normalized)}, config)
            except TransientModelError:
                # 传输超时/连接失败重试耗尽属于基础设施异常：原样抛给主图边界，
                # 保留父图与子图 checkpoint 供 resume 续跑，绝不转成 AuditFailure 业务阻断。
                raise
            except (ModelError, brief_mod.BriefError, verdict_mod.VerdictError, StateContractError) as exc:
                raise AuditFailure(family, stage_id, round_no, f"{type(exc).__name__}: {exc}") from exc
            _maybe_crash_post(ctx, stage_id)
            snapshot = graph.get_state(config)
            values = dict(snapshot.values or {})
        checkpoint_id = _checkpoint_id(snapshot)
    finally:
        store.close()

    return {
        "family": family,
        "stage_id": stage_id,
        "round": int(round_no),
        "thread_id": thread_id,
        "run_id": cfg.parent_thread,
        "verdict": str(values.get("verdict", "")),
        "findings": list(values.get("findings") or []),
        "findings_dropped": int(values.get("findings_dropped", 0) or 0),
        "evidence": list(values.get("evidence") or []),
        "blocked_reads": list(values.get("blocked_reads") or []),
        "provider": str(getattr(ctx.model, "provider", "") or ""),
        "report_path": str(values.get("report_path", "")),
        "prompt_hash": str(values.get("prompt_hash", "")),
        "response_sha256": str(values.get("response_sha256", "")),
        "brief_path": str(values.get("brief_path", "")),
        "brief_sha256": str(values.get("brief_sha256", "")),
        "checkpoint_id": checkpoint_id,
        "artifact": values.get("artifact"),
        "deliverable_diff": dict(values.get("deliverable_diff") or {}),
        "numbers": dict(values.get("numbers") or {}),
        "receipt_check": dict(values.get("receipt_check") or {}),
        "requirement_matrix": list(values.get("requirement_matrix") or []),
        "reused": reused,
    }


# --------------------------------------------------------------------------- 父图节点


def _find_run(
    state: dict[str, Any],
    family: str,
    stage_id: str,
    round_no: int,
    run_id: str,
    brief_sha256: str,
) -> dict[str, Any] | None:
    """台账里找"完全同一轮审核"：run_id + brief 指纹 + family + stage + round 全对上才算复用（NF-1）。"""
    for item in state.get("audit_runs") or []:
        if (
            str(item.get("family")) == family
            and str(item.get("stage_id")) == stage_id
            and int(item.get("round", 0) or 0) == int(round_no)
            and str(item.get("run_id", "")) == run_id
            and str(item.get("brief_sha256", "")) == brief_sha256
        ):
            return item
    return None


def _rework_count(state: dict[str, Any], family: str, stage_id: str) -> int:
    """同一 (family, stage) 已返工几次：先看当前 rework，再看历史里最大的 count。"""
    rework = state.get("rework") or {}
    best = 0
    if str(rework.get("family")) == family and str(rework.get("stage_id")) == stage_id:
        best = int(rework.get("count", 0) or 0)
    for item in state.get("rework_history") or []:
        if str(item.get("family")) == family and str(item.get("stage_id")) == stage_id:
            best = max(best, int(item.get("count", 0) or 0))
    return best


def _stage_round(state: dict[str, Any], stage_id: str) -> int:
    for item in reversed(state.get("handoff_checks") or []):
        if str(item.get("stage_id")) == stage_id:
            return int(item.get("round", 1) or 1)
    runtime = state.get("stage_runtime") or {}
    if str(runtime.get("stage_id")) == stage_id:
        return int(runtime.get("round", 1) or 1)
    return 1


def _run_entry(result: dict[str, Any]) -> dict[str, Any]:
    """写进 state 的台账条目：只放路径 + 哈希 + 结论，不放 prompt 全文与自由文本。"""
    return {
        "run_id": str(result.get("run_id", "")),
        "family": result["family"],
        "stage_id": result["stage_id"],
        "round": int(result["round"]),
        "thread_id": result["thread_id"],
        "verdict": result["verdict"],
        "report_path": result["report_path"],
        "prompt_hash": result["prompt_hash"],
        "brief_path": result["brief_path"],
        "brief_sha256": result["brief_sha256"],
        "checkpoint_id": result["checkpoint_id"],
    }


def _failure_update(exc: AuditFailure) -> dict[str, Any]:
    sys.stderr.write(f"[audit] 审核失败：{exc}\n")
    sys.stderr.flush()
    return {
        "blockers": [exc.code],
        "stage_runtime": {
            "stage_id": exc.stage_id,
            "round": exc.round_no,
            "status": "blocked",
            "blockers": [exc.code],
        },
    }


def _base_update(state: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    update: dict[str, Any] = {"audit_runs": [_run_entry(result)]}
    if result.get("artifact"):
        update["artifacts"] = [result["artifact"]]
    if result.get("report_path"):
        key = (
            f"audit:step:{result['stage_id']}:r{int(result['round'])}"
            if result["family"] == "step"
            else f"audit:final:r{int(result['round'])}"
        )
        update["report_paths"] = {**(state.get("report_paths") or {}), key: result["report_path"]}
    # model_calls 里给审核留一条汇总（mock 下没有 token 数，只记哈希与槽位）
    if result.get("prompt_hash"):
        update["model_calls"] = [{
            "node": f"audit:{result['family']}",
            "slot": SLOT[result["family"]],
            "provider": str(result.get("provider", "")),
            "prompt_hash": result["prompt_hash"],
            "response_sha256": result.get("response_sha256", ""),
            "turn": int(result["round"]),
        }]
    return update


def audit_step_node(state: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """主图节点：逐步审核。通过→audited；打回→回执行体；升级/超限→blocked。"""
    runtime = dict(state.get("stage_runtime") or {})
    if runtime.get("status") == "blocked":
        return {}
    stage_id = str(runtime.get("stage_id", ""))
    round_no = int(runtime.get("round", 1) or 1)
    run_id = str(getattr(ctx, "parent_thread", "") or "")
    brief = projection.audit_brief(state, pilot=ctx.pilot_config) if getattr(ctx, "pilot_config", None) is not None else projection.audit_brief(state)
    try:
        brief_sha = brief_mod.sha256_of(brief_mod.normalize(brief, root=ctx.project_root))
    except brief_mod.BriefError as exc:
        return _failure_update(AuditFailure("step", stage_id, round_no, f"BriefError: {exc}"))
    ledger = _find_run(state, "step", stage_id, round_no, run_id, brief_sha)
    reaudit = False
    if ledger:
        if checkpointer.audit_thread_present(ctx.state_dir, str(ledger.get("thread_id", ""))):
            return {}
        # 台账说有，审核库里没有（审核库被删/挪走）→ 不许跳过，必须重审（NF-6）
        reaudit = True
        sys.stderr.write(
            f"[audit] 台账有 {stage_id} r{round_no} 的审核记录，但审核库里找不到 thread "
            f"{ledger.get('thread_id')} → 重审（audit_state=missing）\n"
        )
        sys.stderr.flush()

    try:
        result = run_audit("step", brief, ctx=ctx, stage_id=stage_id, round_no=round_no)
    except AuditFailure as exc:
        return _failure_update(exc)

    update = _base_update(state, result)
    update["audit_state"] = "reaudited" if reaudit else "ok"
    verdict = result["verdict"]
    if verdict in verdict_mod.PASS_VERDICTS:
        update["stage_runtime"] = {
            "stage_id": stage_id,
            "round": round_no,
            "status": "audited",
            "blockers": [],
        }
        return update

    if verdict == "打回":
        count = _rework_count(state, "step", stage_id) + 1
        scope = list(result["findings"])
        limit = int(getattr(ctx, "audit_max_step_rework", 2) or 2)
        if count > limit:
            code = f"rework_exhausted:{stage_id}"
            update["blockers"] = [code]
            update["stage_runtime"] = {
                "stage_id": stage_id,
                "round": round_no,
                "status": "blocked",
                "blockers": [code],
            }
            return update
        update["rework"] = {"stage_id": stage_id, "count": count, "scope": scope, "family": "step"}
        update["rework_history"] = [{
            "family": "step",
            "stage_id": stage_id,
            "count": count,
            "round": round_no,
            "source_verdict": "打回",
            "scope": scope,
        }]
        update["stage_runtime"] = {
            "stage_id": stage_id,
            "round": round_no,
            "status": "rework",
            "blockers": [],
        }
        return update

    # 升级：绝不当通过
    code = f"escalate:{stage_id}"
    update["blockers"] = [code]
    update["stage_runtime"] = {
        "stage_id": stage_id,
        "round": round_no,
        "status": "blocked",
        "blockers": [code],
    }
    return update


def audit_final_node(state: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """主图节点：终审。通过→收工；打回→回 target_stage 重跑；升级/超限→blocked。"""
    runtime = dict(state.get("stage_runtime") or {})
    if runtime.get("status") == "blocked":
        return {}

    plan = state.get("plan") or {}
    stages = plan.get("stages") or []
    last_stage = str(stages[-1]["stage_id"]) if stages else ""
    final_count = _rework_count(state, "final", last_stage)
    round_no = final_count + 1
    run_id = str(getattr(ctx, "parent_thread", "") or "")
    final_brief = projection.final_brief(state, pilot=ctx.pilot_config) if getattr(ctx, "pilot_config", None) is not None else projection.final_brief(state)
    try:
        brief_sha = brief_mod.sha256_of(brief_mod.normalize(final_brief, root=ctx.project_root))
    except brief_mod.BriefError as exc:
        return _failure_update(AuditFailure("final", last_stage, round_no, f"BriefError: {exc}"))
    ledger = _find_run(state, "final", last_stage, round_no, run_id, brief_sha)
    reaudit = False
    if ledger:
        if checkpointer.audit_thread_present(ctx.state_dir, str(ledger.get("thread_id", ""))):
            return {}
        reaudit = True
        sys.stderr.write(
            f"[audit] 台账有终审 r{round_no} 的记录，但审核库里找不到 thread "
            f"{ledger.get('thread_id')} → 重审（audit_state=missing）\n"
        )
        sys.stderr.flush()

    expected: list[str] = []
    run_no = int(getattr(ctx, "run_no", 1) or 1)
    for stage in stages:
        for item in stage.get("expected_artifacts") or []:
            # 第 2 轮起的 run 把阶段报告写到 `__run<n>` 名下，期望集要跟着换（NF-2 边界）
            expected.append(path_policy.resolve_run_path(str(item), run_no))
    claim_paths = [
        str(path)
        for claim in (state.get("executor_claims") or {}).values()
        for path in (claim.get("abs_paths") or [])
    ]
    audit_report_paths = [
        str(item.get("report_path"))
        for item in (state.get("audit_runs") or [])
        if str(item.get("family")) == "step" and item.get("report_path")
    ]

    try:
        result = run_audit(
            "final",
            final_brief,
            ctx=ctx,
            stage_id=last_stage,
            round_no=round_no,
            expected_artifacts=expected,
            reference_dir=getattr(ctx, "reference_dir", "") or "",
            claim_paths=claim_paths,
            requirement_items=list((state.get("requirement") or {}).get("items") or []),
            audit_report_paths=audit_report_paths,
        )
    except AuditFailure as exc:
        return _failure_update(exc)

    update = _base_update(state, result)
    update["audit_state"] = "reaudited" if reaudit else "ok"
    update["final_audit"] = {
        "receipt_check": dict(result["receipt_check"]),
        "deliverable_diff": {
            key: list(result["deliverable_diff"].get(key) or [])
            for key in ("missing", "extra", "empty", "unreadable")
        },
        "numbers": dict(result.get("numbers") or {}),
        "requirement_matrix": list(result["requirement_matrix"]),
        "verdict": result["verdict"],
    }
    verdict = result["verdict"]
    if verdict in verdict_mod.PASS_VERDICTS:
        update["stage_runtime"] = {
            "stage_id": str(runtime.get("stage_id", "")) or last_stage,
            "round": int(runtime.get("round", 1) or 1),
            "status": "audited",
            "blockers": [],
        }
        return update

    if verdict == "打回":
        target = last_stage
        count = _rework_count(state, "final", target) + 1
        limit = int(getattr(ctx, "audit_max_final_rework", 2) or 2)
        if count > limit:
            code = "final_rework_exhausted"
            update["blockers"] = [code]
            update["stage_runtime"] = {
                "stage_id": target,
                "round": _stage_round(state, target),
                "status": "blocked",
                "blockers": [code],
            }
            return update
        scope = list(result["findings"])
        new_plan = dict(plan)
        new_plan["cursor"] = next(
            (index for index, stage in enumerate(stages) if stage.get("stage_id") == target), 0
        )
        update["plan"] = new_plan
        update["rework"] = {"stage_id": target, "count": count, "scope": scope, "family": "final"}
        update["rework_history"] = [{
            "family": "final",
            "stage_id": target,
            "count": count,
            "round": round_no,
            "source_verdict": "打回",
            "scope": scope,
        }]
        update["stage_runtime"] = {
            "stage_id": target,
            "round": _stage_round(state, target),
            "status": "rework",
            "blockers": [],
        }
        return update

    code = "escalate:final"
    update["blockers"] = [code]
    update["stage_runtime"] = {
        "stage_id": last_stage,
        "round": int(runtime.get("round", 1) or 1),
        "status": "blocked",
        "blockers": [code],
    }
    return update

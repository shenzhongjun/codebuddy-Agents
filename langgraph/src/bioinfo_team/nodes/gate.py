"""M2-lite 人工门禁节点：原生 interrupt 暂停 + Command(resume=...) 放行恢复。

铁律（对应 LangGraph interrupt 语义）：
- LangGraph 恢复时会从该节点**开头**重新执行，所以 `interrupt()` 之前**绝不**写文件、
  绝不跑命令、绝不调模型，只纯读 state 拼门禁问题载荷；
- 用户的答复只来自 `interrupt()` 的返回值（`Command(resume=...)`），主管/模型不能代写放行结论；
- `interrupt()` 返回之后才落盘门禁记录 / 更新需求表，写盘用 `force=True` 保证节点崩溃重入幂等；
- 拒绝放行（reject）写 `gate_rejected:<kind>` 阻断并走 `mark_blocked` 业务终态，
  普通 `resume` 不能绕过；修改口径（revise）清完剩余歧义后才放行，否则回本门禁再问。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from ..policy import paths as path_policy
from ..tools import reports
from .requirement import render_requirement_doc

MAX_GATE_ROUNDS = 5
MAX_FIELD_CHARS = 300  # 单字段摘要字符上限（全文落盘 supervisor/门禁-*.md）
MAX_GATES_KEPT = 5     # gates 列表最多保留最近 5 个不同 gate_id，保证 UTF-8 序列化远低于 16KiB

_DECISION_ALIASES = {
    "approve": "approve",
    "pass": "approve",
    "放行": "approve",
    "通过": "approve",
    "继续": "approve",
    "reject": "reject",
    "refuse": "reject",
    "deny": "reject",
    "拒绝": "reject",
    "不放行": "reject",
    "终止": "reject",
    "abort": "reject",
    "revise": "revise",
    "modify": "revise",
    "修改": "revise",
}


def _clip(text: Any, limit: int = MAX_FIELD_CHARS) -> str:
    return str(text or "")[:limit]


def normalize_decision(raw: Any) -> str:
    """把用户给的 decision 规范化为 approve / reject / revise；不认识直接 ValueError。"""
    key = str(raw or "").strip().lower()
    if not key:
        raise ValueError("门禁答复缺 decision（可选 approve / reject / revise）")
    decision = _DECISION_ALIASES.get(key) or _DECISION_ALIASES.get(str(raw or "").strip())
    if decision not in ("approve", "reject", "revise"):
        raise ValueError(f"不认识的门禁 decision：{raw!r}（可选 approve / reject / revise）")
    return decision


def normalize_gate_answer(raw: Any) -> dict[str, Any]:
    """把 `Command(resume=...)` 传进来的答复收敛成固定四键，避免夹带禁用键或大段正文进 state。

    兼容传纯字符串（如 resume="approve"）或字典（{"decision": ..., "rationale": ..., ...}）。
    """
    if isinstance(raw, str):
        raw = {"decision": raw}
    if not isinstance(raw, dict):
        raise ValueError(f"门禁答复必须是 JSON 对象或决定字符串，收到 {type(raw).__name__}")
    decision = normalize_decision(raw.get("decision"))
    rationale = _clip(raw.get("rationale"), MAX_FIELD_CHARS)

    answers_raw = raw.get("ambiguity_answers") or {}
    if not isinstance(answers_raw, dict):
        raise ValueError("ambiguity_answers 必须是对象（歧义项 → 选定口径）")
    ambiguity_answers = {_clip(k, 120): _clip(v, 300) for k, v in answers_raw.items() if k and v is not None}

    items: list[dict[str, Any]] = []
    for item in raw.get("items") or []:
        if isinstance(item, dict) and item.get("key") and item.get("value") is not None:
            items.append({
                "key": _clip(item["key"], 120),
                "value": _clip(item["value"], 300),
                "source": "用户决策",
                "explicit": True,
            })
    return {
        "decision": decision,
        "rationale": rationale,
        "ambiguity_answers": ambiguity_answers,
        "items": items,
    }


def _upsert_item(items: list[dict[str, Any]], entry: dict[str, Any]) -> None:
    for index, old in enumerate(items):
        if old.get("key") == entry["key"]:
            items[index] = dict(entry)
            return
    items.append(dict(entry))


def _resolved_history(
    state: dict[str, Any], codes: list[str], node: str, now: str, reason: str
) -> list[dict[str, Any]]:
    """把已答复的 `ambiguity:` blocker 记进 blocker_history（不重复追加已 resolved 的）。"""
    history = [dict(item) for item in (state.get("blocker_history") or []) if isinstance(item, dict)]
    already = {str(item.get("code")) for item in history if item.get("resolved")}
    for code in codes:
        if code not in already:
            history.append({
                "code": code,
                "node": node,
                "resolved": True,
                "resolved_at": now,
                "resolved_reason": _clip(reason, 200),
            })
            already.add(code)
    return history


def _merge_gate_record(gates: list[dict[str, Any]], record: dict[str, Any]) -> list[dict[str, Any]]:
    """按 gate_id 合并并只保留最近若干条（防 `gates` 字段超 16KiB，历史详情看落盘文档）。"""
    out = [dict(item) for item in (gates or [])]
    for index, item in enumerate(out):
        if item.get("gate_id") == record["gate_id"]:
            out[index] = record
            return out[-MAX_GATES_KEPT:]
    out.append(record)
    return out[-MAX_GATES_KEPT:]


def _now(state: dict[str, Any]) -> str:
    fake = str((state.get("run") or {}).get("fake_now") or "")
    return fake or datetime.now().isoformat(timespec="seconds")


def _write_gate_doc(
    ctx: Any, record: dict[str, Any], node_name: str
) -> dict[str, Any]:
    """把门禁问答详情落盘到 supervisor/门禁-<kind>.md（force=True，崩溃重入幂等）。"""
    rel_path = f"supervisor/门禁-{record['kind']}.md"
    lines = [
        f"# 人工门禁记录：{record['kind']}",
        "",
        f"- gate_id：{record['gate_id']}",
        f"- 提问轮次：{record.get('round', 1)}",
        f"- 提问时间：{record.get('asked_at') or '—'}",
        f"- 答复时间：{record.get('answered_at') or '—'}",
        f"- 用户决定：{record.get('answer') or '—'}",
        "",
        "## 门禁问题与现状",
        "",
        record.get("question") or "（无）",
        "",
        "## 依据",
        "",
        record.get("evidence") or "（无）",
        "",
        "## 用户补充理由与口径",
        "",
        record.get("rationale") or "（未额外填写）",
        "",
    ]
    artifact, _ = reports.write_text(
        ctx.project_root,
        rel_path,
        "\n".join(lines),
        produced_by=node_name,
        kind="过程物",
        force=True,
    )
    return artifact


def _default_options() -> list[dict[str, str]]:
    return [
        {"id": "approve", "label": "approve：确认放行，按当前口径继续"},
        {"id": "reject", "label": "reject：拒绝放行，终止本轮并写阻断报告"},
        {"id": "revise", "label": "revise：补充/修改口径后重过门禁（可附 ambiguity_answers）"},
    ]


def requirement_gate(state: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """`需求口径` 门禁：`requirement.ambiguities` 非空时 interrupt 停下问用户。"""
    kind = "需求口径"
    gate_id = "gate:需求口径"
    requirement = state.get("requirement") or {}
    ambiguities = list(requirement.get("ambiguities") or [])
    if not ambiguities:
        return {}

    # —— interrupt 之前：只做纯内存计算，绝不写文件 / 跑命令 / 调模型 ——
    question_parts = []
    evidence_parts = []
    for item in ambiguities:
        label = str(item.get("item", ""))
        why = str(item.get("why", ""))
        opts = " / ".join(str(o) for o in (item.get("options") or [])) or "（未给候选）"
        question_parts.append(f"{label}（候选：{opts}）")
        evidence_parts.append(f"{label}：{why}")
    prev = next(
        (g for g in (state.get("gates") or []) if g.get("gate_id") == gate_id),
        None,
    )
    prev_round = int(prev.get("round", 0) or 0) if prev else 0
    payload = {
        "gate_id": gate_id,
        "kind": kind,
        "stage_id": "",
        "question": _clip("；".join(question_parts), 220),
        "evidence": _clip("\n".join(evidence_parts), 260),
        "options": _default_options(),
        "recommendation": "请用户明确选择口径后用 approve 放行；可用 --answer 歧义项=选项 写入口径，或 revise 修改后重过门禁",
        "asked_at": str((state.get("run") or {}).get("fake_now") or ""),
    }

    raw_answer = interrupt_gate(payload)
    norm = normalize_gate_answer(raw_answer)
    now = _now(state)
    round_no = prev_round + 1
    decision = norm["decision"]

    items = [dict(item) for item in (requirement.get("items") or [])]
    remaining = [dict(item) for item in ambiguities]
    touched_codes: list[str] = []

    # 先应用用户显式给出的选项/条目（模型不代写，只照用户输入落账）
    for key, value in norm["ambiguity_answers"].items():
        _upsert_item(items, {"key": key, "value": value, "source": "用户决策", "explicit": True})
        before_len = len(remaining)
        remaining = [item for item in remaining if str(item.get("item")) != key]
        if len(remaining) != before_len:
            touched_codes.append(f"ambiguity:{key}")
    for item in norm["items"]:
        _upsert_item(items, item)

    blockers_add: list[str] = []
    if decision == "revise" and round_no > MAX_GATE_ROUNDS:
        decision = "reject"
        norm["rationale"] = _clip(
            f"{norm['rationale']}（超过单门禁最大问询轮数 {MAX_GATE_ROUNDS}，自动拒绝）"
        )

    if decision == "approve":
        for item in ambiguities:
            code = f"ambiguity:{item.get('item')}"
            if code not in touched_codes:
                touched_codes.append(code)
        remaining = []
        if norm["rationale"]:
            _upsert_item(items, {
                "key": "门禁放行口径说明",
                "value": norm["rationale"],
                "source": "用户决策",
                "explicit": True,
            })
        requirement_update = {"items": items, "ambiguities": []}
    elif decision == "revise":
        requirement_update = {"items": items, "ambiguities": remaining}
        if remaining:
            # 还有没答完的歧义 → 路由回本门禁再问（新一轮 interrupt）
            touched_codes = list(dict.fromkeys(touched_codes))
        else:
            for item in ambiguities:
                code = f"ambiguity:{item.get('item')}"
                if code not in touched_codes:
                    touched_codes.append(code)
    else:  # reject
        blockers_add = [f"gate_rejected:{kind}"]
        for item in ambiguities:
            code = f"ambiguity:{item.get('item')}"
            if code not in touched_codes:
                touched_codes.append(code)
        requirement_update = {"items": items, "ambiguities": remaining}

    asked_at = str((prev or {}).get("asked_at") or payload["asked_at"] or now) if round_no == 1 else now
    record = {
        "gate_id": gate_id,
        "stage_id": "",
        "kind": kind,
        "question": payload["question"],
        "evidence": payload["evidence"],
        "options": payload["options"],
        "recommendation": payload["recommendation"],
        "asked_at": asked_at,
        "answer": decision,
        "answered_at": now,
        "checkpoint_id": None,
        "rationale": norm["rationale"],
        "round": round_no,
    }

    # —— interrupt 返回之后：才写盘 ——
    artifact = _write_gate_doc(ctx, record, "requirement_gate")
    rel_req = path_policy.requirement_doc_path(int(getattr(ctx, "run_no", 1) or 1))
    req_artifact, _ = reports.write_text(
        ctx.project_root,
        rel_req,
        render_requirement_doc(requirement_update),
        produced_by="requirement_gate",
        kind="过程物",
        force=True,
    )
    update: dict[str, Any] = {
        "requirement": requirement_update,
        "gates": _merge_gate_record(list(state.get("gates") or []), record),
        "blocker_history": _resolved_history(
            state, touched_codes, "requirement_gate", now, f"用户门禁答复 {decision}：{norm['rationale']}"
        ),
        "artifacts": [artifact, req_artifact],
        "report_paths": {**(state.get("report_paths") or {}), "需求表": rel_req},
    }
    if blockers_add:
        update["blockers"] = blockers_add
    return update


def doubt_gate(state: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """`疑点` 门禁：消费 `gate_requests` 里 kind=疑点 的请求，逐条 interrupt 等用户放行。

    支持外部（测试/操作员/后续审核或执行节点）把发现的疑点写入 `gate_requests`：
    `{"id": "...", "kind": "疑点", "question": "...", "evidence": "...", "stage_id": "..."}`。
    没有在 interrupt 前写任何文件；用户答复后才移除已处理请求并落盘记录。
    """
    requests = [
        dict(item) for item in (state.get("gate_requests") or [])
        if isinstance(item, dict) and item.get("kind") == "疑点"
    ]
    if not requests:
        return {}
    current = requests[0]
    req_key = str(current.get("id") or f"idx{len(state.get('gate_requests') or []) - len(requests)}")
    gate_id = f"gate:疑点:{req_key}"
    stage_id = str(current.get("stage_id") or "")

    # —— interrupt 之前：纯读 ——
    payload = {
        "gate_id": gate_id,
        "kind": "疑点",
        "stage_id": stage_id,
        "question": _clip(current.get("question") or current.get("item") or "未说明的疑点", 220),
        "evidence": _clip(current.get("evidence") or ""),
        "options": _default_options(),
        "recommendation": "疑点必须用户明确裁定；approve 后继续流程，reject 则阻断收工",
        "asked_at": str((state.get("run") or {}).get("fake_now") or ""),
    }

    raw_answer = interrupt_gate(payload)
    norm = normalize_gate_answer(raw_answer)
    now = _now(state)

    blockers_add: list[str] = []
    if norm["decision"] == "reject":
        blockers_add = ["gate_rejected:疑点"]

    record = {
        "gate_id": gate_id,
        "stage_id": stage_id,
        "kind": "疑点",
        "question": payload["question"],
        "evidence": payload["evidence"],
        "options": payload["options"],
        "recommendation": payload["recommendation"],
        "asked_at": payload["asked_at"] or now,
        "answer": norm["decision"],
        "answered_at": now,
        "checkpoint_id": None,
        "rationale": norm["rationale"],
        "round": 1,
    }

    # 消费掉已答复的这条疑点请求：current 就是列表里第一条 kind=疑点 的请求
    remaining_requests: list[Any] = []
    removed = False
    for item in (state.get("gate_requests") or []):
        if not removed and isinstance(item, dict) and item.get("kind") == "疑点":
            removed = True
            continue
        remaining_requests.append(item)

    artifact = _write_gate_doc(ctx, record, "doubt_gate")
    update: dict[str, Any] = {
        "gates": _merge_gate_record(list(state.get("gates") or []), record),
        "gate_requests": remaining_requests,
        "artifacts": [artifact],
    }
    if blockers_add:
        update["blockers"] = blockers_add
    return update


def interrupt_gate(payload: dict[str, Any]) -> Any:
    """单独封装以便单测断言/隔离；直接调用 LangGraph 原生 interrupt。"""
    from langgraph.types import interrupt

    return interrupt(payload)

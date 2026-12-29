"""审核结论的结构化校验（verdict ∈ 通过|偏差|打回|升级）。

三条硬规矩：
1. findings 去重、每条 ≤200 字、最多 20 条（超了截断并显式说明，不静默丢）；
2. `打回` 但 findings 为空 → 判 `audit_failed`（打回必须说清打回哪几条，否则执行体无从返工）；
3. `升级` 不许当通过处理（路由层会把它变成 blocked + 退出码 1）。
"""

from __future__ import annotations

from typing import Any

VERDICTS = ("通过", "偏差", "打回", "升级")
MAX_FINDING_CHARS = 200
DEFAULT_LIMIT = 20
PASS_VERDICTS = ("通过", "偏差")


class VerdictError(RuntimeError):
    """模型给的结论不合规（不是 JSON 对象、verdict 取值非法、打回却空 findings）。"""


def _clean_list(value: Any, *, name: str, limit: int) -> tuple[list[str], int]:
    """去重 + 截字 + 限量，返回 (清单, 被丢掉的条数)。"""
    if value is None:
        return [], 0
    if not isinstance(value, (list, tuple)):
        raise VerdictError(f"{name} 必须是数组，收到 {type(value).__name__}")
    out: list[str] = []
    for item in value:
        text = str(item or "").strip()
        if not text:
            continue
        text = text[:MAX_FINDING_CHARS]
        if text not in out:
            out.append(text)
    dropped = 0
    if len(out) > limit:
        dropped = len(out) - limit
        out = out[:limit]
    return out, dropped


def normalize(payload: Any, *, limit: int = DEFAULT_LIMIT) -> dict[str, Any]:
    """校验模型给的结论；不合规抛 VerdictError。"""
    if not isinstance(payload, dict):
        raise VerdictError(f"结论必须是 JSON 对象，收到 {type(payload).__name__}")
    verdict = str(payload.get("verdict") or "").strip()
    if verdict not in VERDICTS:
        raise VerdictError(f"verdict 只能是 {list(VERDICTS)}，收到 {verdict!r}")

    findings, dropped = _clean_list(payload.get("findings"), name="findings", limit=limit)
    evidence, _ = _clean_list(payload.get("evidence"), name="evidence", limit=limit)

    if verdict == "打回" and not findings:
        raise VerdictError("verdict=打回 却没有任何 findings：无法定位返工范围，按 audit_failed 处理")

    return {
        "verdict": verdict,
        "findings": findings,
        "evidence": evidence,
        "findings_dropped": dropped,
    }


def merge_evidence(*groups: list[str], limit: int = 40) -> list[str]:
    """合并多来源证据（去重、保序、限量）。"""
    out: list[str] = []
    for group in groups:
        for item in group or []:
            text = str(item or "").strip()
            if text and text not in out:
                out.append(text)
    return out[:limit]

"""独立性锁 1：审核简报（恰好四键）的校验 + 落盘快照。

协议 §2 的"派发三样"落到代码就是四个键：基线路径、目标目录、检查单、项目类型。
多一个键（比如执行体自述）、少一个键，都算契约破坏，直接报错，不做"宽容解析"。

快照必须落盘（`workspace/audit_briefs/<family>_<stage>_r<n>.json`）：P3 的门禁与 P5 的追溯
都要靠它证明"当时发给审核员的到底是这四样"，所以 state 里只存路径 + sha256，不存全文。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from ..policy import paths as path_policy
from . import independence

BRIEF_KEYS = ("baseline_paths", "target_dir", "step_checklist", "project_type")
MAX_PATHS = 12
MAX_CHECKLIST = 20
MAX_ITEM_CHARS = 200
MAX_TARGET_DIR_CHARS = 80
BRIEF_DIR = "workspace/audit_briefs"


class BriefError(RuntimeError):
    """审核简报不合规（键集合不对、路径越界、长度超限、命中读黑名单）。"""


def canonical(brief: dict[str, Any]) -> str:
    return json.dumps(brief, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_of(brief: dict[str, Any]) -> str:
    return hashlib.sha256(canonical(brief).encode("utf-8")).hexdigest()


def _clean_list(value: Any, *, name: str, limit: int) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise BriefError(f"{name} 必须是字符串数组，收到 {type(value).__name__}")
    out: list[str] = []
    for item in value:
        text = str(item or "").strip()
        if not text:
            continue
        if len(text) > MAX_ITEM_CHARS:
            raise BriefError(f"{name} 里有一条超过 {MAX_ITEM_CHARS} 字：{text[:40]}…")
        if text not in out:
            out.append(text)
    if len(out) > limit:
        raise BriefError(f"{name} 最多 {limit} 条，收到 {len(out)} 条")
    return out


def normalize(brief: dict[str, Any], *, root: str | Path | None = None) -> dict[str, Any]:
    """校验并归一化审核简报。任何不合规都抛 BriefError（上层转成 audit_failed）。

    `baseline_paths` 会先按 `independence.normalize` 规范化（去 `./`、补目录尾 `/`、拒 `..`），
    再过同一套读黑名单——和审核员实际读文件时用的是**同一个函数**，不存在两套口径。
    """
    if not isinstance(brief, dict):
        raise BriefError(f"审核简报必须是对象，收到 {type(brief).__name__}")
    keys = set(brief)
    expected = set(BRIEF_KEYS)
    if keys != expected:
        extra = sorted(keys - expected)
        missing = sorted(expected - keys)
        raise BriefError(f"审核简报必须恰好四个键 {list(BRIEF_KEYS)}；多出 {extra}、缺少 {missing}")

    raw_paths = _clean_list(brief.get("baseline_paths"), name="baseline_paths", limit=MAX_PATHS)
    checklist = _clean_list(brief.get("step_checklist"), name="step_checklist", limit=MAX_CHECKLIST)
    target_dir = str(brief.get("target_dir") or "").strip()
    project_type = str(brief.get("project_type") or "").strip()
    if not target_dir:
        raise BriefError("target_dir 不能为空")
    if len(target_dir) > MAX_TARGET_DIR_CHARS:
        raise BriefError(f"target_dir 超过 {MAX_TARGET_DIR_CHARS} 字符：{target_dir[:40]}…")
    if not project_type:
        raise BriefError("project_type 不能为空")

    baseline: list[str] = []
    for path in raw_paths:
        decision = independence.check_read(path, root=root)
        if not decision.allowed:
            raise BriefError(f"baseline_paths 里的 {path!r} 不合规（{decision.rule}）：{decision.reason}")
        if decision.path not in baseline:
            baseline.append(decision.path)

    return {
        "baseline_paths": baseline,
        "target_dir": target_dir,
        "step_checklist": checklist,
        "project_type": project_type,
    }


def snapshot_path(family: str, stage_id: str, round_no: int, run_no: int = 1) -> str:
    stage = stage_id or "all"
    suffix = "" if int(run_no or 1) == 1 else f"__run{int(run_no)}"
    return f"{BRIEF_DIR}/{family}_{stage}_r{int(round_no)}{suffix}.json"


def snapshot_abs(root: str | Path, family: str, stage_id: str, round_no: int, run_no: int = 1) -> Path:
    return path_policy.resolve_write(root, snapshot_path(family, stage_id, round_no, run_no))


def write_snapshot(
    root: str | Path,
    brief: dict[str, Any],
    *,
    family: str,
    stage_id: str,
    round_no: int,
    run_no: int = 1,
) -> tuple[str, str]:
    """把简报写成 JSON 快照，返回 (相对路径, sha256)。同内容重复写会跳过（幂等）。"""
    rel = snapshot_path(family, stage_id, round_no, run_no)
    target = path_policy.resolve_write(root, rel)
    payload = (canonical(brief) + "\n").encode("utf-8")
    if target.is_file() and target.read_bytes() == payload:
        return rel, hashlib.sha256(canonical(brief).encode("utf-8")).hexdigest()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)
    return rel, hashlib.sha256(canonical(brief).encode("utf-8")).hexdigest()


def load_snapshot(root: str | Path, rel_path: str) -> dict[str, Any]:
    target = path_policy.resolve_write(root, rel_path)
    try:
        return json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BriefError(f"简报快照读不出来：{rel_path}（{exc}）") from exc

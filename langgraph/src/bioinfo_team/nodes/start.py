"""on_run_start：确定性入口。

做四件事，全部可重放：
1. 写死项目身份与本次运行信息（`run.fake_now` 是唯一时间来源，节点内部禁止读时钟）；
2. 记录 provenance（仓库 commit、四角色 bundle 哈希合集、模型槽位映射、能力清单哈希）；
3. 把三处可写目录（reports / supervisor / workspace）建好；
4. 把本次用到的手册 bundle 落到 `<state_dir>/prompts/<hash>/`，供事后追溯。

不做的事：不解析需求、不调模型、不碰 inputs/。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..policy import paths as path_policy


def _archive_previous_reports(ctx: Any) -> dict[str, str]:
    """第 2 轮起：把上一轮留在 reports/ 根下的收工报告移进 archive/run<prev>/（NF-7）。

    不删、不改内容，只换位置——这样 `reports/工作报告.md` 永远只代表"当前 run 的报告"，
    status 也不会把上一轮的"已完成"当成本轮结果。
    """
    run_no = int(getattr(ctx, "run_no", 1) or 1)
    if run_no <= 1:
        return {}
    root = Path(ctx.project_root)
    prev = run_no - 1
    moved: dict[str, str] = {}
    for name in ("工作报告.md", "工作报告-未完成.md"):
        src = root / "reports" / name
        if not src.is_file():
            continue
        dst = root / "reports" / "archive" / f"run{prev}" / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        src.replace(dst)
        moved[f"归档:{name}"] = str(dst.relative_to(root)).replace("\\", "/")
    return moved


def on_run_start(state: dict[str, Any], ctx: Any) -> dict[str, Any]:
    project = {
        "name": ctx.project_name,
        "root": str(ctx.project_root),
        "type": ctx.project_type,
    }
    path_policy.ensure_layout(ctx.project_root)
    ctx.warm_bundles()
    archived = _archive_previous_reports(ctx)

    run = {
        "run_id": f"{ctx.project_name}@{ctx.fake_now or 'na'}",
        "mode": ctx.mode,
        "fake_now": ctx.fake_now,
        "provider": ctx.provider,
        # 主库身份令牌：主库被挪走/重建后令牌会变，审核库里的旧结论一律作废（NF-1）
        "instance": str(getattr(ctx, "run_instance", "") or ""),
    }
    return {
        "project": project,
        "run": run,
        "provenance": ctx.provenance(),
        "stage_runtime": {"stage_id": "", "round": 0, "status": "running", "blockers": []},
        "blockers": [],
        "audit_state": "",
        "report_paths": dict(archived),
    }

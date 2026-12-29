"""on_run_start：确定性入口。

做四件事，全部可重放：
1. 写死项目身份与本次运行信息（`run.fake_now` 是唯一时间来源，节点内部禁止读时钟）；
2. 记录 provenance（仓库 commit、四角色 bundle 哈希合集、模型槽位映射、能力清单哈希）；
3. 把三处可写目录（reports / supervisor / workspace）建好；
4. 把本次用到的手册 bundle 落到 `<state_dir>/prompts/<hash>/`，供事后追溯。

不做的事：不解析需求、不调模型、不碰 inputs/。
"""

from __future__ import annotations

from typing import Any

from ..policy import paths as path_policy


def on_run_start(state: dict[str, Any], ctx: Any) -> dict[str, Any]:
    project = {
        "name": ctx.project_name,
        "root": str(ctx.project_root),
        "type": ctx.project_type,
    }
    path_policy.ensure_layout(ctx.project_root)
    ctx.warm_bundles()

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
        "report_paths": {},
    }

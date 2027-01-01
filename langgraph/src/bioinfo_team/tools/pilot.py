"""M3 试点专用工具：`pipeline.snapshot` 与 `workspace.write`（仅 `executor_pilot` 档案挂载）。

- `pipeline.snapshot`：不接受任何代码/参数输入，严格按 `PilotConfig` 把源 R 脚本渲染成
  项目内快照，只改 `project_id` 与 `comparisons`（可逆校验），写盘幂等并留 provenance 记录。
- `workspace.write`：执行体写 `sample_info.txt`、`workspace/shell/*.sh`、`workspace/notes/*.md`
  的唯一入口；写前做 TSV 表头/样本名、sbatch 载体脚本静态校验，绝不写 `rawdata/` 或项目外。
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from ..policy import pilot as pilot_mod
from .registry import ToolResult, ToolSpec
from .reports import write_text

GROUP_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,15}$")
CARRIER_FORBIDDEN = (
    "rm ", "rm\t", "sudo ", "curl ", "wget ", "mv ", "dd ", "mkfs",
    "Rscript -e", "python -c", "--wrap", "/usr/bin/Rscript",
)


def _snapshot(args: dict[str, Any], ctx: Any, profile: dict[str, Any]) -> ToolResult:
    cfg: pilot_mod.PilotConfig | None = getattr(ctx, "pilot_config", None)
    if cfg is None:
        return ToolResult(False, error="当前运行未加载 pilot 配置", rule="pilot_not_configured")
    root = Path(ctx.project_root).resolve()
    source_text = cfg.source_script.read_text(encoding="utf-8")
    text = pilot_mod.render_snapshot(source_text, cfg)
    rel = cfg.snapshot_rel
    payload = text.encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()

    target = root / rel
    if target.exists():
        existing_digest = hashlib.sha256(target.read_bytes()).hexdigest()
        if existing_digest != digest:
            if not bool(getattr(ctx, "force", False)):
                return ToolResult(
                    False,
                    error=f"快照 {rel} 已存在且内容不同；请核对 pilot 参数或加 --force",
                    rule="pilot_write_conflict",
                )
            target.write_bytes(payload)
            skipped = False
        else:
            skipped = True
    else:
        target.write_bytes(payload)
        skipped = False

    provenance_rel = f"workspace/markers/pipeline_snapshot_{cfg.project_id}.json"
    prov = {
        "source_script": str(cfg.source_script),
        "source_sha256": hashlib.sha256(cfg.source_script.read_bytes()).hexdigest(),
        "snapshot_path": rel,
        "snapshot_sha256": digest,
        "project_id": cfg.project_id,
        "comparisons": [[case, ctrl] for case, ctrl in cfg.comparisons],
    }
    prov_target = root / provenance_rel
    prov_target.parent.mkdir(parents=True, exist_ok=True)
    prov_target.write_text(json.dumps(prov, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    artifact = {
        "path": rel,
        "sha256": digest,
        "size": len(payload),
        "produced_by": "executor",
        "kind": "过程物",
    }
    state_text = "已存在同内容，跳过" if skipped else "已写入"
    return ToolResult(
        True,
        text=(
            f"已生成参数化流程快照 {rel}（{state_text}，仅 project_id='{cfg.project_id}' 与 "
            f"{len(cfg.comparisons)} 组比较参数化，其余与源脚本逐字节一致）"
        ),
        data={"artifact": artifact, "snapshot": prov},
    )


def validate_sample_info_tsv(content: str, expected_rows: list[dict[str, str]] | None = None) -> str:
    """校验 sample_info.txt 格式；若提供客户端样本表期望行，行集合必须与之一致。"""
    text = (content or "").replace("\r\n", "\n")
    lines = [line for line in text.split("\n") if line.strip()]
    if len(lines) < 2:
        return "sample_info.txt 至少要表头 + 1 行数据"
    header = lines[0].split("\t")
    required = ["SentrixBarcode_A", "SentrixPosition_A", "Sample_Name", "Sample_Group"]
    if header != required:
        return f"sample_info.txt 表头必须依次为 {required}（tab 分隔），实得 {header}"
    seen_names: set[str] = set()
    seen_pos: set[str] = set()
    for idx, line in enumerate(lines[1:], start=2):
        cols = line.split("\t")
        if len(cols) != 4:
            return f"sample_info.txt 第 {idx} 行不是 4 列 tab 分隔"
        barcode, pos, name, group = (c.strip() for c in cols)
        if not barcode or not pos or not name:
            return f"sample_info.txt 第 {idx} 行芯片号/位置/样本名不能为空"
        if not GROUP_RE.match(group):
            return f"sample_info.txt 第 {idx} 行 Sample_Group={group!r} 不合法（需字母开头、字母数字）"
        if name in seen_names:
            return f"sample_info.txt 样本名重复：{name!r}"
        if (barcode, pos) in seen_pos:
            return f"sample_info.txt 芯片位置重复：{barcode}_{pos}"
        seen_names.add(name)
        seen_pos.add((barcode, pos))
    if expected_rows:
        got_set = {tuple(line.split("\t")) for line in lines[1:]}
        exp_set = {
            (r["SentrixBarcode_A"], r["SentrixPosition_A"], r["Sample_Name"], r["Sample_Group"])
            for r in expected_rows
        }
        if got_set != exp_set:
            return "sample_info.txt 的样本/位置/分组与客户样本关系表不一致（请严格使用视图给出的 sample_rows_from_client_xlsx）"
    return ""


def validate_carrier_script(content: str, cfg: pilot_mod.PilotConfig, root: Path) -> str:
    """校验 sbatch 投递载体脚本：只能调用指定 Rscript 与指定快照脚本，不做危险动作。"""
    text = content or ""
    if "#SBATCH" not in text:
        return "投递脚本缺少 #SBATCH 资源声明头"
    for bad in CARRIER_FORBIDDEN:
        if bad in text:
            return f"投递脚本含禁用片段 {bad!r}"
    if str(cfg.rscript) not in text:
        return f"投递脚本必须写死 champ4.3 Rscript 绝对路径：{cfg.rscript}"
    if cfg.snapshot_rel not in text:
        return f"投递脚本必须调用参数化快照 {cfg.snapshot_rel}，不能直接调用源脚本或自写流程"
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("cd ") and (" /" in stripped and str(root) not in stripped):
            # cd 到非项目根目录属于越界（允许 cd "$PROJ" 等变量形式时只要脚本内 PROJ 指向项目根）
            if "$PROJ" not in stripped and "PROJ=" not in stripped:
                return f"投递脚本 cd 目标必须指向项目根：{line!r}"
        if "$PROJ" in line and line.startswith("PROJ="):
            val = line.split("=", 1)[1].strip().strip('"').strip("'")
            if Path(val).resolve() != root.resolve():
                return f"投递脚本 PROJ 必须等于项目根 {root}，实得 {val}"
    return ""


def _write_bytes_jail(root: Path, rel: str, text: str) -> dict[str, Any]:
    """在已确认路径白名单与词法 jail 通过后写文件，返回 Artifact 结构。"""
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = text.encode("utf-8")
    tmp_path = target.with_name(target.name + ".tmp-write")
    tmp_path.write_bytes(payload)
    tmp_path.replace(target)
    return {
        "path": rel,
        "sha256": hashlib.sha256(payload).hexdigest(),
        "size": len(payload),
        "produced_by": "executor",
        "kind": "过程物",
    }


def _write_workspace(args: dict[str, Any], ctx: Any, profile: dict[str, Any]) -> ToolResult:
    cfg: pilot_mod.PilotConfig | None = getattr(ctx, "pilot_config", None)
    if cfg is None:
        return ToolResult(False, error="当前运行未加载 pilot 配置", rule="pilot_not_configured")
    raw = str(args.get("path", "") or "").strip().replace("\\", "/")
    while raw.startswith("./"):
        raw = raw[2:]
    content = str(args.get("content", "") or "").replace("\r\n", "\n")
    root = Path(ctx.project_root).resolve()

    allowed = False
    kind = "过程物"
    if raw == "sample_info.txt":
        allowed = True
    elif re.fullmatch(r"workspace/shell/[A-Za-z0-9_]{1,64}\.sh", raw):
        allowed = True
    elif re.fullmatch(r"workspace/notes/[A-Za-z0-9_\-\u4e00-\u9fa5]{1,80}\.md", raw):
        allowed = True
    if not allowed:
        return ToolResult(
            False,
            error=f"workspace.write 只允许写 sample_info.txt、workspace/shell/*.sh 或 workspace/notes/*.md，拒绝 {raw!r}",
            rule="pilot_write_rule",
        )
    target = (root / raw).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return ToolResult(False, error=f"写路径解析后越出项目根：{raw!r}", rule="write_jail")

    if raw == "sample_info.txt":
        err = validate_sample_info_tsv(content, pilot_mod.sample_rows_from_xlsx(root) or None)
        if err:
            return ToolResult(False, error=err, rule="pilot_write_rule")
        if target.exists() and target.read_bytes() != content.encode("utf-8") and not bool(getattr(ctx, "force", False)):
            return ToolResult(
                False,
                error="sample_info.txt 已存在且内容不同；样本口径不可静默改写，如确认需改请走人工裁定",
                rule="pilot_write_conflict",
            )
    elif raw.startswith("workspace/shell/"):
        err = validate_carrier_script(content, cfg, root)
        if err:
            return ToolResult(False, error=err, rule="pilot_write_rule")
        if target.exists() and target.read_bytes() != content.encode("utf-8") and not bool(getattr(ctx, "force", False)):
            return ToolResult(
                False, error=f"{raw} 已存在且内容不同（未加 force 不覆盖）", rule="pilot_write_conflict"
            )

    if target.exists() and target.read_bytes() == content.encode("utf-8"):
        artifact = _write_bytes_jail(root, raw, content)
        return ToolResult(
            True,
            text=f"已写入 {raw}（已存在同内容跳过，sha256={artifact['sha256'][:12]}…）",
            data={"artifact": artifact},
        )

    artifact = _write_bytes_jail(root, raw, content)
    return ToolResult(
        True,
        text=f"已写入 {raw}（成功，sha256={artifact['sha256'][:12]}…）",
        data={"artifact": artifact},
    )


SPECS = (
    ToolSpec(
        "pipeline.snapshot",
        "按已批准的 pilot 参数从源 mm285k.R 生成参数化快照（只改 project_id/comparisons，无需也不接受参数）",
        {},
        _snapshot,
    ),
    ToolSpec(
        "workspace.write",
        "写参数表 sample_info.txt 或投递脚本 workspace/shell/*.sh（路径与内容受严格校验）",
        {"path": "sample_info.txt 或 workspace/shell/xxx.sh", "content": "文件正文"},
        _write_workspace,
    ),
)

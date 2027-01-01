"""M3 真实生信试点配置：参数与来源脚本由人工在 TOML 里钉死，模型不能改流程参数。

加载后挂载在 `RunContext.pilot_config` 上；为空时所有 M0/M1/M2 代码路径保持原样。
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9]{1,16}$")
GROUP_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,15}$")
SNAPSHOT_RE = re.compile(r"^[A-Za-z0-9_]+\.R$")

PID_RE = re.compile(r"(?m)^project_id\s*=\s*['\"][^'\"]+['\"]")
COMP_RE = re.compile(r"(?ms)^comparisons\s*<-\s*list\(.*?^\)")


@dataclass(frozen=True)
class PilotConfig:
    source_script: Path
    rscript: Path
    project_id: str
    comparisons: tuple[tuple[str, str], ...]
    snapshot_relpath: str = ""
    out_base: str = "3.数据结果"
    extra_read_dirs: tuple[Path, ...] = ()
    extra_read_files: tuple[Path, ...] = ()
    extra_scripts: tuple[Path, ...] = ()
    python_interpreter: str = "python3"
    expected_lines: tuple[tuple[str, int], ...] = ()
    shell_timeout_s: int = 120
    job_poll_interval_s: float = 20.0
    job_wait_max_s: int = 5400
    job_pd_max_s: int = 1800

    @property
    def snapshot_rel(self) -> str:
        return self.snapshot_relpath or f"mm285k_{self.project_id}_snapshot.R"

    @property
    def out_root(self) -> str:
        return f"{self.out_base}_{self.project_id}"

    @property
    def deliverable_dir(self) -> str:
        return self.out_root

    def expected_line_map(self) -> dict[str, int]:
        return {str(k): int(v) for k, v in self.expected_lines}

    def extra_read_dir_strs(self) -> tuple[str, ...]:
        return tuple(str(p) for p in self.extra_read_dirs)

    def extra_read_file_strs(self) -> tuple[str, ...]:
        return tuple(str(p) for p in self.extra_read_files)

    def extra_script_strs(self) -> tuple[str, ...]:
        return tuple(str(p) for p in self.extra_scripts)

    def allowed_script_paths(self, project_root: Path) -> set[Path]:
        paths = {self.source_script.resolve(), (project_root / self.snapshot_rel).resolve()}
        paths.update(p.resolve() for p in self.extra_scripts)
        return paths


def _rel_key_ok(raw: str) -> bool:
    text = str(raw).strip().replace("\\", "/")
    if not text or text.startswith("/") or text.startswith("~"):
        return False
    parts = [p for p in text.split("/") if p]
    return bool(parts) and ".." not in parts


def load_pilot_config(path: str | Path) -> PilotConfig:
    target = Path(path).expanduser().resolve()
    raw = target.read_bytes()
    data = tomllib.loads(raw.decode("utf-8"))
    section = data.get("pilot")
    if not isinstance(section, dict):
        raise ValueError(f"pilot 配置缺少 [pilot] 表：{target}")

    source_script = Path(str(section["source_script"])).expanduser().resolve()
    rscript = Path(str(section["rscript"])).expanduser().resolve()
    if not source_script.is_file():
        raise ValueError(f"source_script 不存在：{source_script}")
    if not rscript.is_file():
        raise ValueError(f"rscript 不存在：{rscript}")

    project_id = str(section["project_id"]).strip()
    if not PROJECT_ID_RE.match(project_id):
        raise ValueError(f"project_id 只允许字母数字（<=16 位）：{project_id!r}")

    comps_raw = section.get("comparisons") or []
    comparisons: list[tuple[str, str]] = []
    for item in comps_raw:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            raise ValueError(f"comparisons 每项必须是 [case, control]：{item!r}")
        case, control = str(item[0]).strip(), str(item[1]).strip()
        if not GROUP_RE.match(case) or not GROUP_RE.match(control) or case == control:
            raise ValueError(f"比较组名不合法（需字母开头、字母数字，且分子!=分母）：{case!r}/{control!r}")
        pair = (case, control)
        if pair not in comparisons:
            comparisons.append(pair)
    if not comparisons:
        raise ValueError("comparisons 不能为空")

    snapshot_relpath = str(section.get("snapshot_relpath") or "").strip()
    if snapshot_relpath and not SNAPSHOT_RE.match(snapshot_relpath):
        raise ValueError(f"snapshot_relpath 只能是根目录简单 .R 文件名：{snapshot_relpath!r}")

    extra_read_dirs = tuple(Path(str(p)).expanduser().resolve() for p in (section.get("extra_read_dirs") or []))
    extra_read_files = tuple(Path(str(p)).expanduser().resolve() for p in (section.get("extra_read_files") or []))
    extra_scripts = tuple(Path(str(p)).expanduser().resolve() for p in (section.get("extra_scripts") or []))
    for p in extra_scripts:
        if not p.is_file():
            raise ValueError(f"extra_scripts 脚本不存在：{p}")

    exp_map = section.get("expected_lines") or {}
    expected_lines: list[tuple[str, int]] = []
    for k, v in exp_map.items():
        if not _rel_key_ok(str(k)):
            raise ValueError(f"expected_lines 路径不合法：{k!r}")
        expected_lines.append((str(k).replace("\\", "/"), int(v)))

    cfg = PilotConfig(
        source_script=source_script,
        rscript=rscript,
        project_id=project_id,
        comparisons=tuple(comparisons),
        snapshot_relpath=snapshot_relpath,
        out_base=str(section.get("out_base") or "3.数据结果"),
        extra_read_dirs=extra_read_dirs,
        extra_read_files=extra_read_files,
        extra_scripts=extra_scripts,
        python_interpreter=str(section.get("python_interpreter") or "python3"),
        expected_lines=tuple(expected_lines),
        shell_timeout_s=max(5, int(section.get("shell_timeout_s", 120))),
        job_poll_interval_s=max(0.01, float(section.get("job_poll_interval_s", 20.0))),
        job_wait_max_s=max(30, int(section.get("job_wait_max_s", 5400))),
        job_pd_max_s=max(30, int(section.get("job_pd_max_s", 1800))),
    )
    # 预先渲染一遍快照，确保源脚本能按规则精确参数化（fail fast）
    render_snapshot(source_script.read_text(encoding="utf-8"), cfg)
    return cfg


def render_snapshot(source_text: str, cfg: PilotConfig) -> str:
    """只改 `project_id` 与 `comparisons` 两处；其余字节与源脚本完全一致（可逆校验）。"""
    pid_matches = PID_RE.findall(source_text)
    if len(pid_matches) != 1:
        raise ValueError(f"源脚本 project_id 赋值应有且仅有 1 处，实得 {len(pid_matches)}")
    comp_matches = COMP_RE.findall(source_text)
    if len(comp_matches) != 1:
        raise ValueError(f"源脚本 comparisons 块应有且仅有 1 处，实得 {len(comp_matches)}")

    old_pid = pid_matches[0]
    new_pid = f"project_id = '{cfg.project_id}'"
    old_comp = comp_matches[0]
    lines = ["comparisons <- list("]
    for idx, (case, control) in enumerate(cfg.comparisons):
        comma = "," if idx < len(cfg.comparisons) - 1 else ""
        lines.append(f'  c("{case}", "{control}"){comma}')
    lines.append(")")
    new_comp = "\n".join(lines)

    text = PID_RE.sub(lambda _: new_pid, source_text, count=1)
    text = COMP_RE.sub(lambda _: new_comp, text, count=1)
    # 可逆校验：把两处新块换回旧块，必须逐字节还原源文件
    restored = text.replace(new_pid, old_pid, 1).replace(new_comp, old_comp, 1)
    if restored != source_text:
        raise ValueError("快照参数化越界：除 project_id/comparisons 外还有其他改动")
    return text


def expected_pipeline_artifacts(cfg: PilotConfig) -> list[str]:
    """mm285k 标准交付文件（项目内相对路径，不含阶段报告）。"""
    out = [
        f"{cfg.out_root}/QC/MouseQC.xls",
        f"{cfg.out_root}/QC/MouseQC_Methylation.xls",
        f"{cfg.out_root}/QC/MouseRAW_Methylation.xls",
    ]
    for case, control in cfg.comparisons:
        root = f"{cfg.out_root}/{case}_vs_{control}"
        out.extend([
            f"{root}/DMP/all_Probes.xls",
            f"{root}/DMP/DMPs.xls",
            f"{root}/DMR/all_Regions.xls",
            f"{root}/DMR/DMRs.xls",
        ])
    return out


def pilot_view_summary(cfg: PilotConfig) -> dict[str, Any]:
    pairs = [
        {"case": case, "control": control, "dir_name": f"{case}_vs_{control}"}
        for case, control in cfg.comparisons
    ]
    deliverables = ["sample_info.txt", *expected_pipeline_artifacts(cfg)]
    return {
        "source_script": str(cfg.source_script),
        "snapshot_relpath": cfg.snapshot_rel,
        "rscript": str(cfg.rscript),
        "project_id": cfg.project_id,
        "covars": None,
        "comparisons": pairs,
        "out_root": cfg.out_root,
        "deliverable_dir": cfg.deliverable_dir,
        "expected_pipeline_files": deliverables,
        "sample_info_columns": ["SentrixBarcode_A", "SentrixPosition_A", "Sample_Name", "Sample_Group"],
        "extra_allowed_scripts": list(cfg.extra_script_strs()),
    }


def count_lines(path: Path) -> int:
    total = 0
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            total += chunk.count(b"\n")
    return total


def sample_rows_from_xlsx(project_root: str | Path) -> list[dict[str, str]]:
    """只读提取客户样本关系表（根目录 `*对应表*.xlsx`）为 sample_info 行；找不到返回空列表。"""
    root = Path(project_root)
    candidates = sorted(root.glob("*对应表*.xlsx"))
    if not candidates:
        return []
    try:
        import openpyxl  # type: ignore
    except ImportError:
        return []
    try:
        wb = openpyxl.load_workbook(candidates[0], read_only=True, data_only=True)
        ws = wb.worksheets[0]
        rows = list(ws.iter_rows(values_only=True))
        wb.close()
    except Exception:
        return []
    if not rows:
        return []
    header = [str(c or "").strip() for c in rows[0]]
    col_map = {}
    for target, names in (
        ("SentrixBarcode_A", ("SentrixBarcode_A", "SentrixBarcode")),
        ("SentrixPosition_A", ("SentrixPosition_A", "SentrixPosition")),
        ("Sample_Name", ("样本名称", "Sample_Name")),
        ("Sample_Group", ("分组信息", "Sample_Group")),
    ):
        for idx, h in enumerate(header):
            if h in names:
                col_map[target] = idx
                break
    if len(col_map) != 4:
        return []
    out: list[dict[str, str]] = []
    for row in rows[1:]:
        values = {k: str(row[i] if i < len(row) and row[i] is not None else "").strip() for k, i in col_map.items()}
        if values["SentrixBarcode_A"] and values["SentrixPosition_A"] and values["Sample_Name"]:
            out.append(values)
    return out[:64]


def resolve_pilot_config_path(explicit: str | Path | None = None) -> Path | None:
    raw = explicit or os.environ.get("BIOINFO_TEAM_PILOT_CONFIG", "")
    text = str(raw or "").strip()
    return Path(text).expanduser().resolve() if text else None

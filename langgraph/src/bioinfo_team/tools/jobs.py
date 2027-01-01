"""SLURM 投递与完工等待工具：`job.submit` / `job.wait`（仅 `executor_pilot` 档案挂载）。

安全与幂等设计：
- 用 `subprocess.run` 列表参数执行 `sbatch/squeue/sacct`，不经 shell，不吃任何 shell 注入；
- 投递前双重查重：① 项目 `workspace/markers/job_submitted_<stem>.json` 已有 job_id 且在队列/账务里存在；
  ② 当前用户同名 `job-name` 处于 PD/R/CG 的作业已存在 → 直接复用已有 job_id，绝不重复投递；
- 提交成功后先落 marker 再返回；`job.wait` 按固定间隔轮询 `sacct`/`squeue` 到终态或超时，
  日志与 marker 文件路径一并返回。状态字典里只放安全键名（不含 stdout/token 等禁用键）。
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from .registry import ToolResult, ToolSpec

TERMINAL_STATES = frozenset({
    "COMPLETED", "FAILED", "CANCELLED", "TIMEOUT", "OUT_OF_MEMORY",
    "NODE_FAIL", "PREEMPTED", "BOOT_FAIL", "DEADLINE", "REVOKED",
})
RUNNING_STATES = frozenset({"PENDING", "RUNNING", "CONFIGURING", "COMPLETING", "RESIZING"})

JOB_ID_RE = re.compile(r"^\d+$")


def _clean_env() -> dict[str, str]:
    hints = ("KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD")
    return {
        k: v for k, v in os.environ.items()
        if not any(h in k.upper() for h in hints)
    }


def _run_cmd(argv: list[str], cwd: str | Path | None = None, timeout: int = 30) -> tuple[int, str, str]:
    proc = subprocess.run(
        argv,
        cwd=str(cwd) if cwd is not None else None,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=_clean_env(),
        check=False,
    )
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def _squeue_all_jobs() -> list[tuple[str, str, str]]:
    """返回 [(job_id, job_name, state_code)]。"""
    rc, out, _err = _run_cmd(["squeue", "-u", os.environ.get("USER") or "zhouyj", "-h", "-o", "%i|%j|%t"])
    if rc != 0:
        return []
    rows = []
    for line in out.splitlines():
        parts = line.strip().split("|")
        if len(parts) >= 3 and JOB_ID_RE.match(parts[0].strip()):
            rows.append((parts[0].strip(), parts[1].strip(), parts[2].strip()))
    return rows


def _job_status(job_id: str) -> tuple[str, str]:
    """返回 (state_upper_without_suffix, exit_code_str)；查不到返回 ('', '')。"""
    rc, out, _err = _run_cmd(
        ["sacct", "-j", str(job_id), "--parsable2", "--noheader", "-X", "-o", "JobID,State,ExitCode"]
    )
    if rc == 0 and out.strip():
        for line in out.splitlines():
            parts = line.strip().split("|")
            if len(parts) >= 3 and parts[0].split(".")[0] == str(job_id):
                state = parts[1].split("+")[0].strip().upper()
                exit_code = parts[2].strip().split(":")[0]
                return state, exit_code
    # sacct 可能尚未入账，回退 squeue
    rc2, out2, _err2 = _run_cmd(["squeue", "-j", str(job_id), "-h", "-o", "%T|%t"])
    if rc2 == 0 and out2.strip():
        line = out2.splitlines()[0].strip().split("|")
        st_full = line[0].strip().upper()
        code_map = {"PD": "PENDING", "R": "RUNNING", "CG": "COMPLETING", "CF": "CONFIGURING"}
        return code_map.get(st_full, st_full), ""
    return "", ""


def _job_name_from_script(script_path: Path) -> str:
    try:
        for line in script_path.read_text(encoding="utf-8", errors="replace").splitlines():
            stripped = line.strip()
            if stripped.startswith("#SBATCH") and "--job-name=" in stripped:
                return stripped.split("--job-name=", 1)[1].split()[0].strip()
            if stripped.startswith("#SBATCH") and "-J " in stripped:
                return stripped.split("-J", 1)[1].strip().split()[0]
    except OSError:
        pass
    return script_path.stem


def _submit(args: dict[str, Any], ctx: Any, profile: dict[str, Any]) -> ToolResult:
    cfg = getattr(ctx, "pilot_config", None)
    if cfg is None:
        return ToolResult(False, error="当前运行未加载 pilot 配置", rule="pilot_not_configured")
    root = Path(ctx.project_root).resolve()
    raw = str(args.get("script", "") or "").strip().replace("\\", "/")
    while raw.startswith("./"):
        raw = raw[2:]
    script_path = (root / raw).resolve()
    try:
        script_path.relative_to((root / "workspace" / "shell").resolve())
    except ValueError:
        return ToolResult(
            False, error=f"job.submit 只接受 workspace/shell/*.sh：{raw!r}", rule="pilot_write_rule"
        )
    if not script_path.is_file() or script_path.suffix != ".sh":
        return ToolResult(False, error=f"投递脚本不存在：{raw}", rule="pilot_write_rule")

    stem = script_path.stem
    job_name = _job_name_from_script(script_path)
    marker_dir = root / "workspace" / "markers"
    marker_dir.mkdir(parents=True, exist_ok=True)
    marker_path = marker_dir / f"job_submitted_{stem}.json"

    # 查重 1：本地已记录提交的 job_id 仍在队列或账务里
    if marker_path.is_file():
        try:
            prev = json.loads(marker_path.read_text(encoding="utf-8"))
            prev_id = str(prev.get("job_id") or "")
            if JOB_ID_RE.match(prev_id):
                state, exit_code = _job_status(prev_id)
                if state and state in (RUNNING_STATES | TERMINAL_STATES):
                    job = {
                        "job_id": prev_id,
                        "job_name": job_name,
                        "script": raw,
                        "state": state or "SUBMITTED",
                        "reused": True,
                        "exit_code": exit_code or "",
                        "marker_path": marker_path.relative_to(root).as_posix(),
                    }
                    return ToolResult(
                        True,
                        text=f"查重命中：脚本 {raw} 已投递过（job_id={prev_id}，状态 {job['state']}），未重复投递",
                        data={"job": job},
                    )
        except (OSError, ValueError):
            pass

    # 查重 2：SLURM 队列里已有同名 PD/R/CG 作业（SOP 规定的 squeue 查重）
    for jid, jname, st_code in _squeue_all_jobs():
        if jname == job_name and st_code.upper() in ("PD", "R", "CG", "CF"):
            marker_path.write_text(
                json.dumps({"job_id": jid, "job_name": job_name, "script": raw}, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            job = {
                "job_id": jid,
                "job_name": job_name,
                "script": raw,
                "state": "RUNNING" if st_code.upper() == "R" else "PENDING",
                "reused": True,
                "exit_code": "",
                "marker_path": marker_path.relative_to(root).as_posix(),
            }
            return ToolResult(
                True,
                text=f"squeue 查重命中同名运行/排队作业 {jid}（{job_name}），复用该 job_id 未重复投递",
                data={"job": job},
            )

    try:
        rc, out, err = _run_cmd(["sbatch", "--parsable", str(script_path)], cwd=root, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return ToolResult(False, error=f"sbatch 调用失败：{exc}", rule="job_submit_failed")
    if rc != 0:
        detail = (err or out).strip()[:300]
        return ToolResult(False, error=f"sbatch 返回非零（rc={rc}）：{detail}", rule="job_submit_failed")
    token = out.strip().splitlines()[-1].strip()
    job_id = token.split(";")[0].strip()
    if not JOB_ID_RE.match(job_id):
        return ToolResult(False, error=f"sbatch 输出无法解析 job_id：{out!r}", rule="job_submit_failed")

    marker = {
        "job_id": job_id,
        "job_name": job_name,
        "script": raw,
        "submitted_at": _dt.datetime.now().isoformat(timespec="seconds"),
    }
    marker_path.write_text(json.dumps(marker, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    job = {
        "job_id": job_id,
        "job_name": job_name,
        "script": raw,
        "state": "SUBMITTED",
        "reused": False,
        "exit_code": "",
        "marker_path": marker_path.relative_to(root).as_posix(),
    }
    return ToolResult(
        True,
        text=f"已投递 SLURM 作业 job_id={job_id}（job_name={job_name}）；下一步调用 job.wait 等完工，不要重复 sbatch",
        data={"job": job},
    )


def _wait(args: dict[str, Any], ctx: Any, profile: dict[str, Any]) -> ToolResult:
    cfg = getattr(ctx, "pilot_config", None)
    if cfg is None:
        return ToolResult(False, error="当前运行未加载 pilot 配置", rule="pilot_not_configured")
    job_id = str(args.get("job_id", "") or "").strip()
    if not JOB_ID_RE.match(job_id):
        return ToolResult(False, error=f"job_id 必须是纯数字：{job_id!r}", rule="pilot_arg_rule")

    root = Path(ctx.project_root).resolve()
    poll_log = root / "workspace" / "logs" / f"job_{job_id}_poll.log"
    poll_log.parent.mkdir(parents=True, exist_ok=True)

    interval = float(cfg.job_poll_interval_s)
    max_s = int(cfg.job_wait_max_s)
    pd_max_s = int(cfg.job_pd_max_s)
    started = time.monotonic()
    last_state = ""
    pending_started = time.monotonic()
    polls = 0

    while True:
        polls += 1
        state, exit_code = _job_status(job_id)
        now = time.monotonic()
        if state != last_state or polls == 1:
            with open(poll_log, "a", encoding="utf-8") as fh:
                fh.write(f"{_dt.datetime.now().isoformat(timespec='seconds')} state={state or 'UNKNOWN'} exit={exit_code} elapsed={int(now - started)}s\n")
            last_state = state

        if state in TERMINAL_STATES:
            exit_clean = (exit_code or "").split(":")[0].strip()
            ok = state == "COMPLETED" and exit_clean in ("0", "")
            marker_files = sorted(
                p.relative_to(root).as_posix()
                for p in (root / "workspace" / "markers").glob(f"*{job_id}*")
                if p.is_file()
            )
            job = {
                "job_id": job_id,
                "job_name": "",
                "script": "",
                "state": state,
                "reused": False,
                "exit_code": exit_clean if exit_clean != "" else ("0" if state == "COMPLETED" else ""),
                "marker_path": marker_files[-1] if marker_files else "",
                "poll_log": poll_log.relative_to(root).as_posix(),
            }
            text = (
                f"作业 {job_id} 到达终态：{state}（exit_code={job['exit_code']}），耗时 {int(now - started)}s，"
                f"查询 {polls} 次；完工 marker={job['marker_path'] or '（未找到，请核对产物文件）'}；"
                f"轮询记录={job['poll_log']}"
            )
            return ToolResult(ok, text=text, data={"job": job}, error="" if ok else f"slurm_state:{state}", rule="" if ok else "job_failed")

        if state == "PENDING" and (now - pending_started) > pd_max_s:
            return ToolResult(
                False,
                error=f"作业 {job_id} 排队超过 {pd_max_s}s 仍未运行（SLURM 仍在排队，未取消；可稍后 resume 或人工查 squeue）",
                rule="job_wait_timeout",
            )

        if (now - started) > max_s:
            return ToolResult(
                False,
                error=f"等待作业 {job_id} 超过 {max_s}s 仍未终态（当前 {state or '未知'}；SLURM 作业继续在跑，可再次 job.wait 或 resume）",
                rule="job_wait_timeout",
            )
        time.sleep(interval)


SPECS = (
    ToolSpec(
        "job.submit",
        "幂等投递 workspace/shell/*.sh 到 SLURM（自动按 job-name 与本地 marker 查重，绝不重复投递）",
        {"script": "workspace/shell/ 下的 .sh 相对路径"},
        _submit,
    ),
    ToolSpec(
        "job.wait",
        "按 job_id 阻塞等待 SLURM 作业到终态（定期轮询 sacct/squeue，返回终态与退出码，不烧模型轮数）",
        {"job_id": "SLURM 数字作业号"},
        _wait,
    ),
)

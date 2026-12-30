"""跨进程 token 总账：保证多次 run / resume 累计不超过总预算（默认 2000 万）。

设计要点（都很小，够用就行）：
- **默认关闭**：只有设置了 `BIOINFO_TEAM_TOKEN_LEDGER`（账本 JSON 绝对路径）才启用；
  没设时所有函数都是空动作，现有单测与 mock 跑法行为零变化。
- 账本只有两个字段：`{"spent_tokens": 整数, "updated_at": ISO 时间}`；
  **绝不存 prompt、模型正文或 key**。
- 文件不存在视为 0；**文件损坏直接报错拒绝调用**，不静默清零（清一次就等于花超预算）。
- 并发安全：锁加在独立的 `<账本>.lock` 文件上（不能锁会被 `os.replace` 换掉的 JSON 本体），
  更新走"临时文件 + os.replace"原子替换。

环境变量：
- `BIOINFO_TEAM_TOKEN_LEDGER`：账本路径，未设置 = 不记账；
- `BIOINFO_TEAM_TOKEN_BUDGET`：总预算，默认 20000000；
- `BIOINFO_TEAM_RUN_TOKEN_CAP`：单进程 token 帽，未设置或 0 = 不启用。
"""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from .base import ModelError

LEDGER_ENV = "BIOINFO_TEAM_TOKEN_LEDGER"
BUDGET_ENV = "BIOINFO_TEAM_TOKEN_BUDGET"
RUN_CAP_ENV = "BIOINFO_TEAM_RUN_TOKEN_CAP"
DEFAULT_BUDGET = 20_000_000


def ledger_path() -> Path | None:
    """账本路径；未配置返回 None（= 不记账）。"""
    raw = (os.environ.get(LEDGER_ENV) or "").strip()
    return Path(raw).expanduser() if raw else None


def enabled() -> bool:
    return ledger_path() is not None


def total_budget() -> int:
    try:
        return int(os.environ.get(BUDGET_ENV, str(DEFAULT_BUDGET)))
    except ValueError:
        return DEFAULT_BUDGET


def run_cap() -> int:
    """单进程 token 上限；0 表示不启用。"""
    try:
        return int(os.environ.get(RUN_CAP_ENV, "0"))
    except ValueError:
        return 0


@contextmanager
def _locked(path: Path) -> Iterator[None]:
    """账本排他锁：锁的是独立 .lock 文件，避免 JSON 被 os.replace 换掉后锁失效。"""
    lock_path = path.with_name(path.name + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _read_unlocked(path: Path) -> int:
    if not path.exists():
        return 0
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        value = int(data["spent_tokens"])
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise ModelError(
            f"token 账本损坏，拒绝继续（不会静默清零，请人工核对后再修）：{path}：{exc}"
        ) from exc
    if value < 0:
        raise ModelError(f"token 账本数值非法（spent_tokens={value}）：{path}")
    return value


def _write_unlocked(path: Path, value: int) -> None:
    payload = json.dumps(
        {
            "spent_tokens": int(value),
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        },
        ensure_ascii=False,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    handle_fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(handle_fd, "w", encoding="utf-8") as handle:
            handle.write(payload + "\n")
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def spent() -> int:
    """当前累计已消耗 token（只读；未配置账本返回 0）。"""
    path = ledger_path()
    if path is None:
        return 0
    with _locked(path):
        return _read_unlocked(path)


def check(reserve: int, run_tokens: int) -> None:
    """发请求前预检：全局预算或单进程上限不够覆盖本次预留就直接抛错，不发 HTTP。"""
    path = ledger_path()
    if path is None:
        return
    with _locked(path):
        used = _read_unlocked(path)
    budget = total_budget()
    if used + reserve > budget:
        raise ModelError(
            f"TOKEN_BUDGET_EXCEEDED：累计已用 {used} + 本次预留 {reserve} > 总预算 {budget}。"
            f"按约定停下报告，不自行调高上限。账本：{path}"
        )
    cap = run_cap()
    if cap > 0 and run_tokens + reserve > cap:
        raise ModelError(
            f"RUN_TOKEN_CAP_EXCEEDED：本进程已用 {run_tokens} + 本次预留 {reserve} > 单进程上限 {cap}。"
            f"按约定停下报告，不自行调高上限。"
        )


def charge(tokens: int) -> int:
    """把已消耗 token 加进总账（排他锁内"读最新值→加→写回"），返回新的累计值。"""
    path = ledger_path()
    if path is None:
        return 0
    with _locked(path):
        used = _read_unlocked(path)
        new_value = used + max(0, int(tokens))
        _write_unlocked(path, new_value)
        return new_value

"""checkpoint 存储：`<state_dir>/checkpoints.sqlite`，WAL，单写者。

三条硬规则：
1. 打开失败**不自动删库**：明确报错并给出"备份 + 重建"两步命令；
2. 库里记 `state_version`（放在 `bt_meta` 表），版本不符按 v1 存档处理，直接拒绝、不迁移；
3. thread_id 规则集中在这里：
   - 主图：`proj:<项目名>`；
   - `--new-run`：`proj:<项目名>#<n>`（n 从已有存档里推，取 max+1）；
   - P2 预留：`proj:<名>::<stage>::audit<1|2>::r<n>`（本期不生成）。

每个节点结束由 langgraph 自动存档；`on_run_start` 与 `write_report` 的落盘是同步的。
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .state import STATE_VERSION, ensure_supported_version

META_TABLE = "bt_meta"
DB_NAME = "checkpoints.sqlite"
THREAD_PREFIX = "proj:"
RUN_SUFFIX_RE = re.compile(r"^proj:(?P<name>.+)#(?P<no>\d+)$")


class CheckpointError(RuntimeError):
    """存档打不开 / 版本不符 / 写失败。"""


@dataclass
class CheckpointStore:
    path: Path
    conn: sqlite3.Connection
    saver: Any

    def close(self) -> None:
        try:
            self.conn.close()
        except sqlite3.Error:
            pass


def _recovery_hint(path: Path, reason: str) -> str:
    return (
        f"存档打不开：{path}（{reason}）。不会自动删库，请按两步处理：\n"
        f"  1) 备份：mv {path} {path}.bak\n"
        f"  2) 重建：重跑 `bioinfo-team run ...`（会自动建新库）"
    )


def open_store(state_dir: str | Path) -> CheckpointStore:
    base = Path(state_dir).expanduser()
    try:
        base.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise CheckpointError(f"状态目录不可建：{base}：{exc}") from exc
    path = base / DB_NAME

    try:
        conn = sqlite3.connect(path, check_same_thread=False)
    except sqlite3.Error as exc:
        raise CheckpointError(_recovery_hint(path, str(exc))) from exc

    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            f"CREATE TABLE IF NOT EXISTS {META_TABLE} (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        row = conn.execute(f"SELECT value FROM {META_TABLE} WHERE key = 'state_version'").fetchone()
        if row is None:
            conn.execute(
                f"INSERT INTO {META_TABLE}(key, value) VALUES ('state_version', ?)", (str(STATE_VERSION),)
            )
            conn.commit()
        else:
            try:
                found = int(row[0])
            except (TypeError, ValueError) as exc:
                raise CheckpointError(f"state_version 值非法：{row[0]!r}（{path}）") from exc
            ensure_supported_version(found)
    except sqlite3.DatabaseError as exc:
        conn.close()
        raise CheckpointError(_recovery_hint(path, str(exc))) from exc
    except Exception:
        conn.close()
        raise

    try:
        from langgraph.checkpoint.sqlite import SqliteSaver
    except ImportError as exc:  # pragma: no cover
        conn.close()
        raise CheckpointError("缺少 langgraph-checkpoint-sqlite，无法打开存档") from exc

    saver = SqliteSaver(conn)
    saver.setup()
    return CheckpointStore(path=path, conn=conn, saver=saver)


def main_thread_id(project_name: str) -> str:
    return f"{THREAD_PREFIX}{project_name}"


def run_thread_id(project_name: str, run_no: int | None) -> str:
    if run_no is None:
        return main_thread_id(project_name)
    return f"{THREAD_PREFIX}{project_name}#{int(run_no)}"


def next_run_no(existing_threads: list[str], project_name: str) -> int:
    highest = 0
    for thread in existing_threads:
        match = RUN_SUFFIX_RE.match(thread or "")
        if match and match.group("name") == project_name:
            highest = max(highest, int(match.group("no")))
    return highest + 1


def list_threads(saver: Any) -> list[str]:
    try:
        return sorted({item.config["configurable"]["thread_id"] for item in saver.list(None)})
    except Exception:  # pragma: no cover - 空库/驱动差异时当作没有存档
        return []


def count_checkpoints(saver: Any, config: dict[str, Any]) -> int:
    try:
        return sum(1 for _ in saver.list(config))
    except Exception:  # pragma: no cover
        return 0

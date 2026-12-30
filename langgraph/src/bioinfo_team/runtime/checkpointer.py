"""checkpoint 存储：主库 `<state_dir>/checkpoints.sqlite`，审核库 `<state_dir>/checkpoints_audit.sqlite`。

两库**分文件、分连接、分事务**（独立性锁 3）：审核子图只写审核库，父图节点只把
`AuditResult` 写回主任务状态；两边不会因为一次 commit 把对方的锁拖住。

三条硬规则：
1. 打开失败**不自动删库**：明确报错并给出"备份 + 重建"两步命令；
2. 库里记 `state_version`（放在 `bt_meta` 表），版本不符（<2）直接拒绝、不迁移；
3. thread_id 规则集中在这里：
   - 主图：`proj:<项目名>`；
   - `--new-run`：`proj:<项目名>#<n>`（n 从已有存档里推，取 max+1）；
   - 逐步审核：`proj:<名>::step:<stage>::r<n>`；
   - 终审：`proj:<名>::final::r<n>`。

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
AUDIT_DB_NAME = "checkpoints_audit.sqlite"
THREAD_PREFIX = "proj:"
AUDIT_THREAD_SEP = "::"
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
        f"  2) 重建：重跑 `bioinfo-team run ...`（会自动建新库）\n"
        f"注意两个库要一起处理：主库 checkpoints.sqlite 里的 audit_runs 台账要求审核库里\n"
        f"有同名 thread（`<主库 thread>::step:<stage>::r<n>`）。只挪/只删审核库会让台账指向空，\n"
        f"status/doctor 会报 audit_state=missing，此时重跑会重审，不会复用旧结论。"
    )


def open_store(state_dir: str | Path) -> CheckpointStore:
    return _open(Path(state_dir).expanduser() / DB_NAME, Path(state_dir).expanduser())


def open_audit_store(state_dir: str | Path) -> CheckpointStore:
    """审核库：独立文件、独立连接（独立性锁 3）。"""
    return _open(Path(state_dir).expanduser() / AUDIT_DB_NAME, Path(state_dir).expanduser())


def _open(path: Path, base: Path) -> CheckpointStore:
    try:
        base.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise CheckpointError(f"状态目录不可建：{base}：{exc}") from exc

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


def audit_step_thread_id(parent_thread: str, stage_id: str, round_no: int) -> str:
    """逐步审核的独立 thread：**带上父图 thread 的 run 命名空间**（`--new-run` 后不复用旧审核）。"""
    base = parent_thread or f"{THREAD_PREFIX}unknown"
    return f"{base}{AUDIT_THREAD_SEP}step:{stage_id}{AUDIT_THREAD_SEP}r{int(round_no)}"


def audit_final_thread_id(parent_thread: str, round_no: int) -> str:
    base = parent_thread or f"{THREAD_PREFIX}unknown"
    return f"{base}{AUDIT_THREAD_SEP}final{AUDIT_THREAD_SEP}r{int(round_no)}"


def audit_db_info(state_dir: str | Path) -> dict[str, Any]:
    """只读：审核库路径、是否已建、字节数、thread 数（status / audit show 用）。"""
    path = Path(state_dir).expanduser() / AUDIT_DB_NAME
    info: dict[str, Any] = {"path": str(path), "exists": path.is_file(), "size": 0, "threads": 0}
    if not path.is_file():
        return info
    try:
        info["size"] = path.stat().st_size
        conn = sqlite3.connect(path)
        try:
            rows = conn.execute("SELECT DISTINCT thread_id FROM checkpoints").fetchall()
        finally:
            conn.close()
        info["threads"] = len({str(row[0]) for row in rows if row and row[0]})
    except sqlite3.Error:
        info["threads"] = -1
    return info


def list_audit_threads(state_dir: str | Path) -> list[str]:
    path = Path(state_dir).expanduser() / AUDIT_DB_NAME
    if not path.is_file():
        return []
    try:
        conn = sqlite3.connect(path)
        try:
            rows = conn.execute("SELECT DISTINCT thread_id FROM checkpoints").fetchall()
        finally:
            conn.close()
    except sqlite3.Error:  # pragma: no cover
        return []
    return sorted({str(row[0]) for row in rows if row and row[0]})


def next_run_no(existing_threads: list[str], project_name: str) -> int:
    highest = 0
    for thread in existing_threads:
        match = RUN_SUFFIX_RE.match(thread or "")
        if match and match.group("name") == project_name:
            highest = max(highest, int(match.group("no")))
    return highest + 1


def run_no_of(thread_id: str) -> int:
    """主图 thread → run 序号：`proj:<名>` 是第 1 轮，`proj:<名>#<n>` 是第 n+1 轮。"""
    match = RUN_SUFFIX_RE.match(thread_id or "")
    if not match:
        return 1
    return int(match.group("no")) + 1


def drop_audit_thread(state_dir: str | Path, thread_id: str) -> bool:
    """把审核库里某个 thread 的存档整条删掉（旧结论作废、强制重审时用）。

    能拿到 saver.delete_thread 就用它；拿不到就退回直接删表行（两个库都是我们自己的文件）。
    """
    store = open_audit_store(state_dir)
    try:
        deleter = getattr(store.saver, "delete_thread", None)
        if callable(deleter):
            deleter(thread_id)
            return True
        conn = getattr(store.saver, "conn", None)
        if conn is None:
            return False
        with conn:
            for table in ("writes", "checkpoints"):
                try:
                    conn.execute(f"DELETE FROM {table} WHERE thread_id = ?", (thread_id,))
                except sqlite3.Error:
                    return False
        return True
    finally:
        store.close()


def audit_stale_threads(state_dir: str | Path) -> list[str]:
    """审核库里"主库已经找不到对应 run"的 thread（主库被挪走/重建后就是这种）。

    判据：审核存档里的 `main_instance` 不在主库现存任一 `run.token` 里；没有 token 的旧存档按 run_id 近似。
    """
    state_dir = Path(state_dir).expanduser()
    live_tokens: set[str] = set()
    live_threads: set[str] = set()
    if (state_dir / DB_NAME).is_file():
        store = open_store(state_dir)
        try:
            for thread in list_threads(store.saver):
                live_threads.add(thread)
                config = {"configurable": {"thread_id": thread}}
                for item in store.saver.list(config):
                    values = dict((getattr(item, "checkpoint", {}) or {}).get("channel_values") or {})
                    token = str((values.get("run") or {}).get("instance", "") or "")
                    if token:
                        live_tokens.add(token)
        finally:
            store.close()
    stale: list[str] = []
    for item in dump_audit_values(state_dir):
        values = item.get("values") or {}
        token = str(values.get("main_instance", "") or "")
        run_id = str(values.get("run_id", "") or "")
        if token:
            if token not in live_tokens:
                stale.append(item["thread_id"])
        elif run_id and run_id not in live_threads:
            stale.append(item["thread_id"])
    return sorted(set(stale))


def audit_thread_present(state_dir: str | Path, thread_id: str) -> bool:
    """审核库里有没有这个 thread 的存档（NF-6：台账说有，库里也必须真有）。"""
    return thread_id in set(list_audit_threads(state_dir))


def audit_threads_for(state_dir: str | Path, main_thread: str) -> list[str]:
    """只属于本轮（`<主库 thread>::` 前缀）的审核 thread —— status 里的计数按它算。"""
    prefix = f"{main_thread}{AUDIT_THREAD_SEP}"
    return [item for item in list_audit_threads(state_dir) if item.startswith(prefix)]


def audit_consistency(
    state_dir: str | Path, main_values: list[dict[str, Any]] | None = None
) -> dict[str, list[str]]:
    """两库一致性双向检查（NF-6）。

    - `stale`：审核库里有 thread，但主库找不到对应 run（主库被挪走/重建）；
    - `missing`：主库台账 `audit_runs` 说要审过，但审核库里没有那条 thread（审核库被删/挪走）。
    """
    existing = set(list_audit_threads(state_dir))
    missing: list[str] = []
    for values in main_values or []:
        for item in values.get("audit_runs") or []:
            thread = str(item.get("thread_id", "") or "")
            if thread and thread not in existing and thread not in missing:
                missing.append(thread)
    return {"stale": audit_stale_threads(state_dir), "missing": missing}


def all_main_values(saver: Any) -> list[dict[str, Any]]:
    """主库每个 thread 的最新一份状态（两库一致性检查用，只读）。"""
    out: list[dict[str, Any]] = []
    for thread in list_threads(saver):
        config = {"configurable": {"thread_id": thread}}
        try:
            items = list(saver.list(config))
        except Exception:  # pragma: no cover
            continue
        if items:
            out.append(dict((getattr(items[0], "checkpoint", {}) or {}).get("channel_values") or {}))
    return out


ARTIFACT_RUN_RE = re.compile(r"__run(?P<no>\d+)\.(?:md|json|tsv|log)$")


def artifact_run_max(project_root: str | Path) -> int:
    """磁盘上已有产物的最大 run 号（主库被删时靠它续号，NF-7）。"""
    root = Path(project_root).expanduser()
    highest = 0
    for base in (root / "reports", root / "supervisor", root / "workspace" / "audit_briefs"):
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if not path.is_file():
                continue
            match = ARTIFACT_RUN_RE.search(path.name)
            if match:
                highest = max(highest, int(match.group("no")))
    return highest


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


def peek_audit_values(state_dir: str | Path, thread_id: str) -> dict[str, Any]:
    """只读：从审核库取某个 thread 的最新一份状态（CLI audit show/replay 与测试共用）。"""
    store = open_audit_store(state_dir)
    try:
        config = {"configurable": {"thread_id": thread_id}}
        items = list(store.saver.list(config))
    finally:
        store.close()
    if not items:
        return {}
    for item in items:
        values = dict((getattr(item, "checkpoint", {}) or {}).get("channel_values") or {})
        if values.get("verdict"):
            return values
    return dict((getattr(items[0], "checkpoint", {}) or {}).get("channel_values") or {})


def dump_audit_values(state_dir: str | Path) -> list[dict[str, Any]]:
    """只读：把审核库里**每一个 checkpoint** 的 channel_values 全倒出来（C4 扫描用）。

    返回 `[{"thread_id": ..., "checkpoint_id": ..., "values": {...}}, ...]`。
    """
    store = open_audit_store(state_dir)
    out: list[dict[str, Any]] = []
    try:
        for thread_id in list_audit_threads(state_dir):
            config = {"configurable": {"thread_id": thread_id}}
            for item in store.saver.list(config):
                checkpoint = getattr(item, "checkpoint", {}) or {}
                out.append({
                    "thread_id": thread_id,
                    "checkpoint_id": str(checkpoint.get("id", "")),
                    "values": dict(checkpoint.get("channel_values") or {}),
                })
    finally:
        store.close()
    return out

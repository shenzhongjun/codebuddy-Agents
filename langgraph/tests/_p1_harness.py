"""P1 验收公共夹具：复制假项目、隔离环境变量、跑 CLI、给仓库/项目拍哈希快照。

原则：
- 测试只用 `tests/fixtures/` 里的假项目与假剧本，不复制真实手册、不碰真实项目数据；
- 每次跑都在临时目录里新建副本，保证 B8"零改动"可断言；
- 环境变量全部走 `env()` 上下文，跑完还原，避免测试互相污染。
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import tempfile
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
DRAFT_ROOT = TESTS_DIR.parent
REPO_ROOT = DRAFT_ROOT.parent  # 手册真源（含 agents/ 与 skills/）
FIXTURES = TESTS_DIR / "fixtures"
MOCK_DIR = FIXTURES / "mock"
PROJECT_SRC = FIXTURES / "project"

FAKE_NOW = "2026-12-30T00:00:00+08:00"
API_KEY_SENTINEL = "sk-TEST-SENTINEL-NEVER-STORED"

MANAGED_ENV = (
    "BIOINFO_TEAM_REPO",
    "BIOINFO_TEAM_STATE_DIR",
    "BIOINFO_TEAM_PROVIDER",
    "BIOINFO_TEAM_FAKE_NOW",
    "BIOINFO_TEAM_MOCK_SCRIPT",
    "BIOINFO_TEAM_API_KEY",
    "BIOINFO_TEAM_BASE_URL",
    "BIOINFO_TEAM_CRASH_AFTER",
    "BIOINFO_TEAM_MODELS_CONFIG",
    "BIOINFO_TEAM_SECRETS_FILE",
    # M0 起新增的真跑护栏：不列入托管会在用例之间互相污染（例如阶段上限漏到下一条用例）
    "BIOINFO_TEAM_EXECUTOR_FIXED",
    "BIOINFO_TEAM_MAX_STAGES",
    "BIOINFO_TEAM_EXECUTOR_MAX_TURNS",
    "BIOINFO_TEAM_AUDIT_MAX_TURNS",
    "BIOINFO_TEAM_TOKEN_LEDGER",
    "BIOINFO_TEAM_TOKEN_BUDGET",
    "BIOINFO_TEAM_RUN_TOKEN_CAP",
    "BIOINFO_TEAM_MAX_TOKENS",
    "BIOINFO_TEAM_HTTP_TIMEOUT",
)


@contextlib.contextmanager
def env(**overrides):
    """先清空所有托管变量，再按 overrides 设置；退出时逐项还原。"""
    saved = {key: os.environ.get(key) for key in MANAGED_ENV}
    try:
        for key in MANAGED_ENV:
            os.environ.pop(key, None)
        for key, value in overrides.items():
            if value is not None:
                os.environ[key] = str(value)
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def standard_env(tmp_path: Path, script: str = "e2e.toml", **extra) -> dict:
    """测试用环境：模型配置与密钥都指向不存在的临时路径，保证用例不碰本机真配置/真网络。"""
    base = {
        "BIOINFO_TEAM_REPO": str(REPO_ROOT),
        "BIOINFO_TEAM_STATE_DIR": str(tmp_path / "state"),
        "BIOINFO_TEAM_PROVIDER": "mock",
        "BIOINFO_TEAM_FAKE_NOW": FAKE_NOW,
        "BIOINFO_TEAM_MOCK_SCRIPT": str(MOCK_DIR / script),
        "BIOINFO_TEAM_API_KEY": API_KEY_SENTINEL,
        "BIOINFO_TEAM_MODELS_CONFIG": str(tmp_path / "no-models.toml"),
        "BIOINFO_TEAM_SECRETS_FILE": str(tmp_path / "no-secrets.toml"),
    }
    base.update(extra)
    return base


def copy_project(tmp_path: Path, name: str = "proj") -> Path:
    target = Path(tmp_path) / name
    shutil.copytree(PROJECT_SRC, target)
    return target


def run_cli(argv: list[str]) -> tuple[int, str, str]:
    """在进程内跑 CLI，返回 (退出码, stdout, stderr)。SystemExit 也转成退出码。"""
    from bioinfo_team.runtime import cli as cli_mod

    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli_mod.main(list(argv))
    except SystemExit as exc:  # argparse / resolve_* 的显式退出
        code = exc.code if isinstance(exc.code, int) else 1
    return int(code), out.getvalue(), err.getvalue()


def state_of(state_dir: Path, project: str = "demo") -> dict:
    from bioinfo_team.runtime import checkpointer, runner

    store = checkpointer.open_store(state_dir)
    try:
        thread = runner.find_thread(store, project)
    finally:
        store.close()
    assert thread, f"{state_dir} 下找不到 {project} 的存档"
    return runner.peek_state(state_dir, thread)


def files_snapshot(root: Path, skip_names: set[str] | None = None) -> dict[str, str]:
    """递归哈希：相对路径 → sha256（跳过 .git、__pycache__ 等噪声目录）。"""
    skip = {"__pycache__", ".git", ".pytest_cache", ".venv"}
    skip |= set(skip_names or ())
    snapshot: dict[str, str] = {}
    root = Path(root)
    for path in sorted(root.rglob("*")):
        if any(part in skip for part in path.relative_to(root).parts):
            continue
        if path.is_file():
            snapshot[str(path.relative_to(root)).replace("\\", "/")] = hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
    return snapshot


def tmpdir() -> tempfile.TemporaryDirectory:
    return tempfile.TemporaryDirectory()


def mermaid() -> str:
    from bioinfo_team.graph import main as graph_main

    return graph_main.mermaid()


def json_out(text: str) -> dict:
    return json.loads(text)


# --------------------------------------------------------------------------- P2 审核帮助


def audit_values(state_dir: Path, thread_id: str) -> dict:
    """读审核库里某个 thread 的最新状态（不允许改）。"""
    from bioinfo_team.runtime import checkpointer

    return checkpointer.peek_audit_values(state_dir, thread_id)


def audit_threads(state_dir: Path) -> list[str]:
    from bioinfo_team.runtime import checkpointer

    return checkpointer.list_audit_threads(state_dir)


def audit_thread(state_dir: Path, needle: str) -> str:
    matches = [item for item in audit_threads(state_dir) if needle in item]
    assert matches, f"{state_dir} 下没有含 {needle} 的审核 thread：{audit_threads(state_dir)}"
    return sorted(matches)[-1]


def all_audit_states(state_dir: Path) -> dict[str, dict]:
    """审核库全部 thread 的最新状态（C4 用来断言"一个字都没泄漏"）。"""
    return {thread: audit_values(state_dir, thread) for thread in audit_threads(state_dir)}


def every_audit_checkpoint(state_dir: Path) -> list[dict]:
    """审核库里**每一个** checkpoint（不只是每个 thread 的最新一条）。"""
    from bioinfo_team.runtime import checkpointer

    return checkpointer.dump_audit_values(state_dir)


def brief_snapshots(project: Path) -> dict[str, str]:
    """项目里落盘的简报快照（相对路径 → 原始文本）。"""
    base = Path(project) / "workspace" / "audit_briefs"
    if not base.is_dir():
        return {}
    return {
        str(path.relative_to(project)).replace("\\", "/"): path.read_text(encoding="utf-8")
        for path in sorted(base.glob("*.json"))
    }


def audit_reports(project: Path) -> list[str]:
    return sorted(path.name for path in (project / "reports").glob("审核*.md"))

"""prompt bundle 的哈希与 provenance 生成。

哈希定义（P0 契约，见 P0实施简报 §6.3）：

    bundle_hash = sha256(
        b"bioinfo-team-prompt-bundle\\0v1\\0"
        + 角色名 + b"\\0"
        + 项目类型 + b"\\0"
        + sha256(manifest 字节)
        + 按相对路径升序的每一份源文件 [相对路径 + b"\\0" + sha256(源文件字节)]
    )

要点：
- 只吃"源字节 + manifest + 角色 + 类型"及稳定的相对路径，**不含**时间戳、绝对路径、
  主机名、用户名——换机器/重跑必须得到同一个哈希。
- 源文件按相对路径排序后逐个喂入，任何一份内容变化都会改变结果。
- manifest 整份参与哈希：改动任一角色的裁剪规则，所有角色的哈希都会变。
  这是刻意的——"规则版本"指整份装配清单的版本，不是单角色切片。
- 源文件路径也参与哈希：文件改名 = 规则版本变了，应当可见。
"""

from __future__ import annotations

import hashlib
import platform
import subprocess
from datetime import datetime, timezone
from pathlib import Path

DOMAIN_PREFIX = b"bioinfo-team-prompt-bundle\x00v1\x00"
ASSEMBLER_ID = "bioinfo_team.prompts.assemble@0.0.0+p0"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def bundle_hash(role: str, project_type: str, manifest_bytes: bytes,
                sources: list[tuple[str, bytes]]) -> str:
    """按契约计算 bundle 哈希；sources 为 [(相对路径, 源文件字节)]。"""
    h = hashlib.sha256()
    h.update(DOMAIN_PREFIX)
    h.update(role.encode("utf-8"))
    h.update(b"\x00")
    h.update(project_type.encode("utf-8"))
    h.update(b"\x00")
    h.update(hashlib.sha256(manifest_bytes).digest())
    for rel_path, data in sorted(sources, key=lambda item: item[0]):
        h.update(rel_path.encode("utf-8"))
        h.update(b"\x00")
        h.update(hashlib.sha256(data).digest())
    return h.hexdigest()


def repo_commit(repo_root: Path) -> str | None:
    """仓库 commit；不是 git 仓库或 git 不可用时返回 None（不阻断装配）。"""
    try:
        out = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=10, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    return out.stdout.strip() or None


def build_provenance(*, role: str, project_type: str, manifest_version: int,
                     manifest_path: str, bundle_hash_value: str,
                     bundle_text: bytes, sources: list[tuple[str, bytes]],
                     trims: list[dict[str, object]], repo_root: Path,
                     generated_at: str | None = None) -> dict:
    """生成 provenance.json 的内容（不含任何手册正文，只含路径与哈希）。"""
    return {
        "role": role,
        "project_type": project_type,
        "bundle_hash": bundle_hash_value,
        "bundle_sha256": sha256_bytes(bundle_text),
        "bundle_bytes": len(bundle_text),
        "manifest": {
            "path": manifest_path,
            "version": manifest_version,
            "sha256": "",  # 由调用方填充（需要在同一次读取里取字节）
        },
        "repo_commit": repo_commit(repo_root),
        "generated_at": generated_at or datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "sources": [{"path": rel, "sha256": sha256_bytes(data)} for rel, data in sorted(sources, key=lambda i: i[0])],
        "trims": trims,
        "environment": {
            "assembler": ASSEMBLER_ID,
            "python": platform.python_version(),
            "hostname": platform.node(),
        },
    }

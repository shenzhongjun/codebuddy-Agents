"""终审的清单级交付差异（只看"该有的有没有、多的有没有、空的有没有"）。

**不做数值重算**：那是 P4 的事（`final_audit.numbers` 在 P2 里恒为空对象）。

期望集 = 计划里的 `expected_artifacts` ∪ 参考项目 `deliverable/` 清单；
实际集 = 项目 `deliverable/`（`settings.audit.deliverable_dir`）下的所有文件。
白名单后缀（`*.log` / `*.tmp` / `*.md5` / `README*`）不算"多出来的"。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

WHITELIST_SUFFIXES = (".log", ".tmp", ".md5")
WHITELIST_NAME_PREFIXES = ("README",)
MAX_LISTED = 40


def _rel(path: Path, root: Path) -> str:
    try:
        return str(path.relative_to(root)).replace("\\", "/")
    except ValueError:
        return str(path).replace("\\", "/")


def list_files(root: str | Path, rel_dir: str) -> list[str]:
    """列出某个子目录下的全部文件（项目内相对路径，排序）。目录不存在时返回空清单。"""
    base = Path(root)
    target = base / rel_dir
    if not target.is_dir():
        return []
    return sorted(
        _rel(path, base) for path in target.rglob("*") if path.is_file()
    )


def is_whitelisted(rel_path: str) -> bool:
    name = Path(rel_path).name
    return name.endswith(WHITELIST_SUFFIXES) or name.startswith(WHITELIST_NAME_PREFIXES)


def expected_from_reference(
    reference_root: str | Path | None,
    *,
    deliverable_dir: str = "deliverable",
) -> list[str]:
    """参考项目的交付清单 → 映射成本项目的相对路径（`deliverable/<相对名>`）。"""
    if not reference_root:
        return []
    ref = Path(reference_root).expanduser()
    names = list_files(ref, deliverable_dir)
    out: list[str] = []
    for rel in names:
        inner = rel[len(deliverable_dir) + 1:] if rel.startswith(deliverable_dir + "/") else Path(rel).name
        mapped = f"{deliverable_dir}/{inner}"
        if mapped not in out:
            out.append(mapped)
    return sorted(out)


def compare(
    expected: list[str],
    root: str | Path,
    *,
    deliverable_dir: str = "deliverable",
    check_extra: bool = True,
) -> dict[str, Any]:
    """清单级对账。只报事实：缺了什么、多了什么、哪些是空的、哪些读不了。

    `check_extra=False`（没给参考项目时）不做"多出"判定，并在 notes 里写明，避免把正常交付
    误判成偏差。
    """
    base = Path(root)
    expected_set = sorted({item for item in expected if item})
    actual = list_files(root, deliverable_dir)
    actual_set = set(actual)

    missing: list[str] = []
    empty: list[str] = []
    unreadable: list[str] = []
    notes: list[str] = []

    for rel in expected_set:
        target = base / rel
        if not target.exists():
            missing.append(rel)
            continue
        if target.is_dir():
            notes.append(f"{rel} 是目录、不是文件")
            missing.append(rel)
            continue
        try:
            size = target.stat().st_size
            with open(target, "rb") as fh:
                fh.read(1)
        except OSError as exc:
            unreadable.append(f"{rel}（{exc}）")
            continue
        if size == 0:
            empty.append(rel)

    extra = [
        rel for rel in actual
        if rel not in set(expected_set) and not is_whitelisted(rel)
    ] if check_extra else []

    return {
        "expected": expected_set[:MAX_LISTED],
        "actual": actual[:MAX_LISTED],
        "missing": missing[:MAX_LISTED],
        "extra": extra[:MAX_LISTED],
        "empty": empty[:MAX_LISTED],
        "unreadable": unreadable[:MAX_LISTED],
        "notes": notes[:MAX_LISTED],
    }


def findings_from(diff: dict[str, Any]) -> list[str]:
    """把差异转成可定位的 findings（每条都能一眼看出改哪个文件）。"""
    out: list[str] = []
    for rel in diff.get("missing", []):
        out.append(f"缺期望产物：{rel}")
    for rel in diff.get("extra", []):
        out.append(f"交付目录里多出未声明文件：{rel}")
    for rel in diff.get("empty", []):
        out.append(f"文件 0 字节：{rel}")
    for rel in diff.get("unreadable", []):
        out.append(f"文件不可读：{rel}")
    for item in diff.get("mismatch", []):
        out.append(f"数值与已知基线不符：{item}")
    for note in diff.get("notes", []):
        out.append(f"清单异常：{note}")
    return out

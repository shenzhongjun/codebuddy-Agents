"""bioinfo-team 命令行（P0 范围）。

P0 命令：
  doctor                     自检（检查项 / 结果 / 证据 三列，任一 FAIL 即非零退出）
  prompt list                角色 × 项目类型矩阵（标注可生成/不可生成及原因）
  prompt show <role>         打印渲染结果（含 <!-- src: ... --> 段落标记）
  prompt diff <role>         与已落盘 bundle 对比，指到"哪个源文件哪一节"
  bundle snapshot            落盘 ~/work/team-state/prompts/<hash>/ 并打印哈希
  graph --mermaid            输出占位图结构

P1 才实现的命令（run / status / gate）只给明确提示，不静默。
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import platform
import shutil
import sys
import tomllib
from pathlib import Path

from bioinfo_team import __version__
from bioinfo_team.graph import main as graph_main
from bioinfo_team.prompts import assemble as assembler

SETTINGS_PATH = Path(__file__).resolve().parent.parent / "config" / "settings.toml"
# 在移植范围内的 4 个角色（sysops 已于 2026-12-29 移出范围，不参与装配与自检）
REQUIRED_AGENT_FILES = (
    "agents/bioinfo-supervisor.md",
    "agents/bioinfo-executor.md",
    "agents/bioinfo-audit-step.md",
    "agents/bioinfo-audit-final.md",
)
MIN_PYTHON = (3, 11)

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_USAGE = 2


def _display_width(text: str) -> int:
    """中文字符按两列宽计算，保证表格对齐（等宽终端）。"""
    import unicodedata

    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)


def _pad(text: str, width: int) -> str:
    return text + " " * max(0, width - _display_width(text))


# --------------------------------------------------------------------------- 配置


def load_settings(path: Path | None = None) -> dict:
    target = Path(path) if path is not None else SETTINGS_PATH
    if not target.is_file():
        return {}
    with open(target, "rb") as fh:
        return tomllib.load(fh)


def _expand(value: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(value)))


def resolve_repo_root(args: argparse.Namespace, settings: dict) -> Path:
    candidates: list[tuple[str, str]] = []
    if getattr(args, "repo", None):
        candidates.append(("--repo", args.repo))
    if os.environ.get("BIOINFO_TEAM_REPO"):
        candidates.append(("BIOINFO_TEAM_REPO", os.environ["BIOINFO_TEAM_REPO"]))
    configured = settings.get("paths", {}).get("repo_root")
    if configured:
        candidates.append(("settings.paths.repo_root", configured))

    for source, raw in candidates:
        path = _expand(raw)
        if (path / "agents").is_dir() and (path / "skills").is_dir():
            return path.resolve()
    tried = "、".join(f"{src}={raw}" for src, raw in candidates) or "（无候选）"
    raise SystemExit(
        f"[repo] 找不到手册根（需要同时存在 agents/ 与 skills/）。已尝试：{tried}\n"
        f"        用 --repo <仓库根> 或环境变量 BIOINFO_TEAM_REPO 指定，"
        f"或在 settings.toml 的 paths.repo_root 里配置。"
    )


def resolve_state_dir(args: argparse.Namespace, settings: dict) -> Path:
    if getattr(args, "state_dir", None):
        return _expand(args.state_dir)
    if os.environ.get("BIOINFO_TEAM_STATE_DIR"):
        return _expand(os.environ["BIOINFO_TEAM_STATE_DIR"])
    configured = settings.get("paths", {}).get("state_dir")
    if configured:
        return _expand(configured)
    return _expand("~/work/team-state")


def resolve_manifest(args: argparse.Namespace, settings: dict) -> Path:
    if getattr(args, "manifest", None):
        return _expand(args.manifest)
    return assembler.DEFAULT_MANIFEST


# --------------------------------------------------------------------------- doctor


def _check(name: str, ok: bool | None, evidence: str) -> tuple[str, str, str]:
    status = "PASS" if ok is True else ("WARN" if ok is None else "FAIL")
    return status, name, evidence


# settings.toml 里"当前代码真的会读"的键；其余键是 P1 占位（见 settings.toml 注释）
WIRED_SETTING_KEYS = frozenset({"paths.repo_root", "paths.state_dir", "paths.secrets_file"})


def _flatten_setting_keys(data: dict, prefix: str = "") -> list[str]:
    keys: list[str] = []
    for key, value in data.items():
        dotted = f"{prefix}{key}"
        if isinstance(value, dict):
            keys.extend(_flatten_setting_keys(value, dotted + "."))
        else:
            keys.append(dotted)
    return keys


def collect_checks(args: argparse.Namespace, settings: dict) -> list[tuple[str, str, str]]:
    """组装 doctor 的检查项（拆出来是为了让单测能直接断言某一项的状态）。"""
    checks: list[tuple[str, str, str]] = []

    version = platform.python_version()
    checks.append(_check("Python ≥ 3.11", sys.version_info[:2] >= MIN_PYTHON, f"{version}（{sys.executable}）"))

    try:
        import tomllib as _tomllib  # noqa: F401

        checks.append(_check("tomllib 可用", True, "stdlib tomllib 导入成功"))
    except ImportError as exc:  # pragma: no cover
        checks.append(_check("tomllib 可用", False, f"导入失败：{exc}"))

    # F1：配置里有"写了但没人读"的键 → 必须说出来，不能让用户以为改了就生效
    present_keys = _flatten_setting_keys(settings)
    unwired = sorted(key for key in present_keys if key not in WIRED_SETTING_KEYS)
    checks.append(_check(
        "配置键已接线",
        True if not unwired else None,
        "全部接线" if not unwired else f"未接线（P1 才生效，勿依赖）：{unwired}",
    ))

    try:
        repo_root = resolve_repo_root(args, settings)
        checks.append(_check("手册根可定位", True, str(repo_root)))
    except SystemExit as exc:
        checks.append(_check("手册根可定位", False, str(exc).splitlines()[0]))
        repo_root = None

    missing_agents = [rel for rel in REQUIRED_AGENT_FILES if not (repo_root / rel).is_file()] if repo_root else list(REQUIRED_AGENT_FILES)
    checks.append(_check(
        "4 个在范围内的 agent 定义齐全",
        not missing_agents,
        f"缺失 {missing_agents}" if missing_agents else f"{len(REQUIRED_AGENT_FILES)}/{len(REQUIRED_AGENT_FILES)} 存在",
    ))

    manifest_path = resolve_manifest(args, settings)
    manifest = None
    try:
        manifest = assembler.load_manifest(manifest_path)
        checks.append(_check(
            "装配清单可解析",
            True,
            f"version={manifest.get('manifest_version')} roles={len(manifest['roles'])} types={manifest['types']}",
        ))
    except assembler.AssemblyError as exc:
        checks.append(_check("装配清单可解析", False, str(exc)))

    if manifest and repo_root:
        problems = []
        required: list[str] = []
        for role, spec in manifest["roles"].items():
            required.extend((spec["agent"], spec["skill"]))
        # F2：协议文件也是装配输入，任一角色声明 protocol=true 就必须一起校验
        if any(spec["protocol"] for spec in manifest["roles"].values()):
            protocol_file = manifest.get("protocol_file")
            if protocol_file:
                required.append(protocol_file)
            else:
                problems.append("装配清单声明了 protocol=true 但没给 protocol_file")
        for rel in required:
            try:
                assembler._resolve_source(repo_root, rel)
            except assembler.AssemblyError as exc:
                problems.append(str(exc))
        checks.append(_check(
            "清单内源文件全部存在",
            not problems,
            f"{len(required)} 份全部可读（含协作协议）" if not problems else "；".join(problems),
        ))

    state_dir = resolve_state_dir(args, settings)
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        probe = state_dir / ".doctor-probe"
        probe.write_text("ok\n", encoding="utf-8")
        probe.unlink()
        checks.append(_check("状态目录可写", True, str(state_dir)))
    except OSError as exc:
        checks.append(_check("状态目录可写", False, f"{state_dir}：{exc}"))

    secrets = _expand(settings.get("paths", {}).get("secrets_file", "~/.config/bioinfo-team/secrets.toml"))
    if not secrets.is_file():
        checks.append(_check("凭据文件（缺则 warn）", None, f"未找到 {secrets}；P0-06 模型连通前补齐"))
    else:
        mode = oct(secrets.stat().st_mode & 0o777)
        checks.append(_check("凭据文件（缺则 warn）", True if mode == "0o600" else None, f"{secrets} mode={mode}"))

    missing_deps = [name for name in ("langgraph", "langchain_core") if importlib.util.find_spec(name) is None]
    checks.append(_check(
        "运行依赖已安装",
        not missing_deps,
        "全部已安装" if not missing_deps else f"缺 {missing_deps}（P0-01 在本地 lgteam 环境安装）",
    ))

    commit = None
    if repo_root:
        from bioinfo_team.prompts.hashing import repo_commit

        commit = repo_commit(repo_root)
    checks.append(_check("仓库 commit 可读", None if commit is None else True, commit or "非 git 仓库或 git 不可用（不影响装配）"))
    return checks


def cmd_doctor(args: argparse.Namespace) -> int:
    settings = load_settings(getattr(args, "settings", None))
    checks = collect_checks(args, settings)

    width = max(_display_width(name) for _, name, _ in checks)
    print(f"bioinfo-team doctor  {__version__}")
    print(f"{_pad('结果', 4)}  {_pad('检查项', width)}  证据")
    print("-" * (8 + width + 40))
    for status, name, evidence in checks:
        print(f"{_pad(status, 4)}  {_pad(name, width)}  {evidence}")

    failed = [name for status, name, _ in checks if status == "FAIL"]
    warned = [name for status, name, _ in checks if status == "WARN"]
    print()
    print(f"汇总：PASS={sum(1 for s, _, _ in checks if s == 'PASS')} "
          f"WARN={len(warned)} FAIL={len(failed)}")
    if failed:
        print(f"结论：不通过（{failed}）")
        return EXIT_FAIL
    print("结论：通过（WARN 项不阻断，但需在 P0-06/P1 前补齐）")
    return EXIT_OK


# --------------------------------------------------------------------------- prompt


def _role_type_pairs(manifest: dict, role: str | None = None, ptype: str | None = None) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for role_name, spec in manifest["roles"].items():
        if role and role_name != role:
            continue
        for candidate in manifest["types"]:
            if ptype and candidate != ptype:
                continue
            if candidate in spec["types"]:
                pairs.append((role_name, candidate))
    return pairs


def cmd_prompt_list(args: argparse.Namespace) -> int:
    settings = load_settings(getattr(args, "settings", None))
    manifest = assembler.load_manifest(resolve_manifest(args, settings))
    types = manifest["types"]
    roles = list(manifest["roles"])

    col = max(_display_width(role) for role in roles) + 2
    header = _pad("角色", col) + "".join(_pad(t, 16) for t in types)
    print(header)
    print("-" * _display_width(header))
    for role in roles:
        spec = manifest["roles"][role]
        cells = [("可生成" if ptype in spec["types"] else "不可生成") for ptype in types]
        print(_pad(role, col) + "".join(_pad(cell, 16) for cell in cells))
    ready = sum(1 for role in roles for ptype in types if ptype in manifest["roles"][role]["types"])
    missing = [
        (role, ptype)
        for role in roles
        for ptype in types
        if ptype not in manifest["roles"][role]["types"]
    ]
    print()
    for role, ptype in missing:
        reason = manifest["roles"][role].get("unavailable_reason", "该角色未声明此项目类型")
        print(f"不可生成：{role} × {ptype} —— {reason}")
    print(f"可生成 {ready} 格（{len(roles)} 角色 × {len(types)} 类型），不可生成 {len(missing)} 格")
    print(f"模型槽位（真实模型名待 G0-1）：" + "、".join(
        f"{role}={manifest['roles'][role]['model_slot']}" for role in roles
    ))
    return EXIT_OK


def cmd_prompt_show(args: argparse.Namespace) -> int:
    settings = load_settings(getattr(args, "settings", None))
    repo_root = resolve_repo_root(args, settings)
    bundle = assembler.assemble(
        args.role, args.type, repo_root=repo_root, manifest_path=resolve_manifest(args, settings)
    )
    sys.stdout.write(bundle.bundle_text)
    sys.stdout.flush()
    # F12：哈希标记走 stderr，stdout 保持"纯 bundle"，可直接 `> system.md`
    print(f"<!-- bundle_hash={bundle.hash} role={bundle.role} type={bundle.project_type} "
          f"sections={len(bundle.segments)} trims={len(bundle.trims)} -->", file=sys.stderr)
    return EXIT_OK


def _find_stored_bundle(state_dir: Path, role: str, ptype: str, hash_value: str | None) -> Path:
    import json

    prompts_dir = state_dir / "prompts"
    if hash_value:
        candidate = prompts_dir / hash_value
        if not candidate.is_dir():
            raise SystemExit(f"[prompt diff] 找不到 bundle：{candidate}")
        return candidate
    matches: list[tuple[str, Path]] = []
    if prompts_dir.is_dir():
        for entry in prompts_dir.iterdir():
            prov = entry / "provenance.json"
            if not prov.is_file():
                continue
            try:
                data = json.loads(prov.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                continue
            if data.get("role") == role and data.get("project_type") == ptype:
                matches.append((data.get("generated_at", ""), entry))
    if not matches:
        raise SystemExit(
            f"[prompt diff] {state_dir}/prompts/ 下没有 role={role} type={ptype} 的已落盘 bundle；"
            f"先跑 `bioinfo-team bundle snapshot --role {role} --type {ptype}`。"
        )
    matches.sort(key=lambda item: item[0])
    return matches[-1][1]


def cmd_prompt_diff(args: argparse.Namespace) -> int:
    settings = load_settings(getattr(args, "settings", None))
    repo_root = resolve_repo_root(args, settings)
    state_dir = resolve_state_dir(args, settings)
    manifest_path = resolve_manifest(args, settings)
    current = assembler.assemble(args.role, args.type, repo_root=repo_root, manifest_path=manifest_path)
    stored_dir = _find_stored_bundle(state_dir, args.role, args.type, getattr(args, "hash", None))
    stored_prov, stored_segments = assembler.load_bundle(stored_dir)

    print(f"对比：{stored_dir}（hash={stored_prov.get('bundle_hash', '?')}）")
    print(f"      → 当前渲染（hash={current.hash}）")
    print()
    if stored_prov.get("bundle_hash") == current.hash:
        print("哈希一致：源文件与装配清单都没变。")
        return EXIT_OK

    changes = assembler.diff_bundles(stored_segments, current.segments)
    if changes:
        width_src = min(48, max(len(c["source"]) for c in changes))
        print(f"{'变化':<8}{'源文件':<{width_src + 2}}{'小节'}")
        print("-" * (width_src + 30))
        for change in changes:
            print(f"{change['change']:<8}{change['source']:<{width_src + 2}}{change['section']}")
        print()
        print(f"差异 {len(changes)} 处。")
    else:
        print("小节内容无差异：变化发生在清单/裁剪规则或 frontmatter 等未分段区域。")

    stored_sources = {item["path"]: item["sha256"] for item in stored_prov.get("sources", [])}
    current_sources = {rel: __import__("hashlib").sha256(data).hexdigest() for rel, data in current.sources}
    print()
    print("源文件哈希：")
    for rel in sorted(set(stored_sources) | set(current_sources)):
        old = stored_sources.get(rel, "（旧 bundle 无）")
        new = current_sources.get(rel, "（新 bundle 无）")
        flag = "相同" if old == new else "变化"
        print(f"  {flag}  {rel}")
        if flag == "变化":
            print(f"        {old[:16]}… → {new[:16]}…")
    if stored_prov.get("manifest", {}).get("sha256") != current.manifest_sha256:
        print(f"  变化  {current.manifest_path}（装配清单/裁剪规则变了）")
    return EXIT_OK


# --------------------------------------------------------------------------- bundle


def cmd_bundle_snapshot(args: argparse.Namespace) -> int:
    settings = load_settings(getattr(args, "settings", None))
    repo_root = resolve_repo_root(args, settings)
    state_dir = resolve_state_dir(args, settings)
    manifest_path = resolve_manifest(args, settings)
    manifest = assembler.load_manifest(manifest_path)

    if args.all:
        pairs = _role_type_pairs(manifest)
    elif args.role:
        if not args.type:
            raise SystemExit("[bundle snapshot] 指定 --role 时必须同时给 --type")
        pairs = _role_type_pairs(manifest, args.role, args.type)
        if not pairs:
            raise SystemExit(f"[bundle snapshot] 角色 {args.role} 不支持类型 {args.type}：不可生成")
    else:
        raise SystemExit("[bundle snapshot] 需要 --all 或 --role/--type")

    failures: list[str] = []
    print(f"{'角色':<14}{'类型':<14}{'哈希':<20}{'状态':<8}目录")
    print("-" * 96)
    for role, ptype in pairs:
        try:
            bundle = assembler.assemble(role, ptype, repo_root=repo_root, manifest_path=manifest_path)
            target, existed = assembler.write_bundle(bundle, state_dir)
        except assembler.AssemblyError as exc:
            failures.append(f"{role}×{ptype}: {exc}")
            print(f"{role:<14}{ptype:<14}{'-':<20}{'失败':<8}{exc}")
            continue
        status = "已存在" if existed else "已落盘"
        print(f"{role:<14}{ptype:<14}{bundle.hash[:16] + '…':<20}{status:<8}{target}")
    print()
    if failures:
        print(f"失败 {len(failures)} 项：")
        for item in failures:
            print(f"  - {item}")
        return EXIT_FAIL
    print(f"全部成功：{len(pairs)} 个 bundle，落盘于 {state_dir / 'prompts'}")
    if args.all:
        # F8：不可生成的格子必须说出来，避免"只看 snapshot 的人以为 5×4 全生成了"
        skipped = [
            (role, ptype)
            for role, spec in manifest["roles"].items()
            for ptype in manifest["types"]
            if ptype not in spec["types"]
        ]
        if skipped:
            detail = "、".join(
                f"{role}×{ptype}（{manifest['roles'][role].get('unavailable_reason', '未声明该类型')}）"
                for role, ptype in skipped
            )
            print(f"未装配 {len(skipped)} 格：{detail}")
    return EXIT_OK


# --------------------------------------------------------------------------- graph


def cmd_graph(args: argparse.Namespace) -> int:
    if args.mermaid:
        sys.stdout.write(graph_main.mermaid())
        return EXIT_OK
    import json

    print(json.dumps(graph_main.graph_spec(), ensure_ascii=False, indent=2))
    return EXIT_OK


# --------------------------------------------------------------------------- P1 占位


def cmd_not_implemented(args: argparse.Namespace) -> int:
    print(f"[{args.command}] P1 未实现：P0 只交付骨架、手册装配器与 bundle 哈希。", file=sys.stderr)
    print("         计划：P1 做 on_run_start / executor / validate_handoff / checkpointer / CLI run·status；"
          "P3 做门禁（gate）。", file=sys.stderr)
    return EXIT_USAGE


# --------------------------------------------------------------------------- 入口


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bioinfo-team",
        description="codebuddy-Agents LangGraph 移植（P0：骨架 + 手册装配器 + bundle 哈希）",
    )
    parser.add_argument("--version", action="version", version=f"bioinfo-team {__version__}")
    parser.add_argument("--repo", help="手册根（含 agents/ 与 skills/），默认取环境变量或 settings.toml")
    parser.add_argument("--state-dir", dest="state_dir", help="运行期状态目录，默认 ~/work/team-state")
    parser.add_argument("--manifest", help="装配清单路径，默认包内 prompts/manifest.toml")
    parser.add_argument("--settings", help="settings.toml 路径（调试用）")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("doctor", help="自检（检查项 / 结果 / 证据）")

    prompt = sub.add_parser("prompt", help="手册装配相关")
    prompt_sub = prompt.add_subparsers(dest="prompt_command", required=True)

    prompt_sub.add_parser("list", help="角色 × 项目类型矩阵")

    show = prompt_sub.add_parser("show", help="打印某个角色+类型的渲染结果")
    show.add_argument("role")
    show.add_argument("--type", default="support", help="项目类型，默认 support")

    diff = prompt_sub.add_parser("diff", help="与已落盘 bundle 对比")
    diff.add_argument("role")
    diff.add_argument("--type", default="support")
    diff.add_argument("--hash", help="指定对比的 bundle 哈希，默认取该角色+类型最新一份")

    bundle = sub.add_parser("bundle", help="bundle 落盘")
    bundle_sub = bundle.add_subparsers(dest="bundle_command", required=True)
    snapshot = bundle_sub.add_parser("snapshot", help="落盘 prompts/<hash>/ 并打印哈希")
    snapshot.add_argument("--all", action="store_true", help="所有可生成的角色×类型")
    snapshot.add_argument("--role")
    snapshot.add_argument("--type")

    g = sub.add_parser("graph", help="输出图结构")
    g.add_argument("--mermaid", action="store_true", help="输出 mermaid 文本")

    for name, help_text in (
        ("run", "P1 未实现"),
        ("status", "P1 未实现"),
        ("gate", "P3 未实现"),
    ):
        sub.add_parser(name, help=help_text)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "doctor":
        return cmd_doctor(args)
    if args.command == "prompt":
        if args.prompt_command == "list":
            return cmd_prompt_list(args)
        if args.prompt_command == "show":
            return cmd_prompt_show(args)
        if args.prompt_command == "diff":
            return cmd_prompt_diff(args)
    if args.command == "bundle":
        if args.bundle_command == "snapshot":
            return cmd_bundle_snapshot(args)
    if args.command == "graph":
        return cmd_graph(args)
    if args.command in ("run", "status", "gate"):
        return cmd_not_implemented(args)
    parser.error("未知命令")
    return EXIT_USAGE


if __name__ == "__main__":
    raise SystemExit(main())

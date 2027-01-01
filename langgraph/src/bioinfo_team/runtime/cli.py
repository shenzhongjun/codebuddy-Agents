"""bioinfo-team 命令行（P1）。

P0 已有：doctor、prompt list/show/diff、bundle snapshot、graph。
P1 新增：run / resume / status，另外 doctor 多三项检查（存档可写、能力清单一致、剧本可解析）。

退出码约定（全局统一）：
  0 = 真做完（报告写出来了、产物齐了）
  1 = 阻断或失败（blocked 报告 / 模型节点报错 / 存档异常）
  2 = 用法或配置问题（缺 provider/model/key、剧本缺格、参数不对、门禁暂停但未给答复）
  3 = 人工门禁暂停（已 interrupt 挂起，等待 resume --decision ... 放行）

M2-lite 起 `gate` 不再是占位：不带答复参数时只读查看当前挂起门禁与历史记录，带 `--decision` 等参数时等价于提交门禁答复的 resume。
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import platform
import sys
import tomllib
from pathlib import Path

from bioinfo_team import __version__
from bioinfo_team.graph import main as graph_main
from bioinfo_team.models import registry as model_registry
from bioinfo_team.models.base import ModelConfigError
from bioinfo_team.models.mock import load_script
from bioinfo_team.prompts import assemble as assembler
from bioinfo_team.runtime import checkpointer
from bioinfo_team.runtime import runner
from bioinfo_team.runtime.state import PROJECT_TYPES
from bioinfo_team.tools import registry as tools_registry

SETTINGS_PATH = Path(__file__).resolve().parent.parent / "config" / "settings.toml"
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
EXIT_GATE_PAUSED = 3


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


WIRED_SETTING_KEYS = frozenset({
    "paths.repo_root",
    "paths.state_dir",
    "paths.secrets_file",
    "audit.deliverable_dir",
    "audit.reference_root",
    "audit.max_step_rework",
    "audit.max_final_rework",
    "audit.findings_limit",
    "audit.report_max_kb",
})


def _flatten_setting_keys(data: dict, prefix: str = "") -> list[str]:
    keys: list[str] = []
    for key, value in data.items():
        dotted = f"{prefix}{key}"
        if isinstance(value, dict):
            keys.extend(_flatten_setting_keys(value, dotted + "."))
        else:
            keys.append(dotted)
    return keys


def _check_capabilities(manifest: dict | None) -> tuple[str, str, str]:
    """能力清单可解析 + 档位与 manifest 一致 + 工具 id 全注册。"""
    try:
        capabilities, digest = tools_registry.load_capabilities()
    except tools_registry.CapabilityError as exc:
        return _check("能力清单与档位一致", False, str(exc))

    known = set(tools_registry.known_tool_ids())
    problems: list[str] = []
    profiles = capabilities["profiles"]
    for name, profile in profiles.items():
        missing = [tool for tool in profile.get("tools", []) if tool not in known]
        if missing:
            problems.append(f"档位 {name} 引用未注册工具 {missing}")
    for role, spec in (manifest or {}).get("roles", {}).items():
        profile_name = spec.get("tools_profile")
        if not profile_name:
            problems.append(f"{role} 缺 tools_profile")
        elif profile_name not in profiles:
            problems.append(f"{role} 指向不存在的档位 {profile_name}")

    evidence = (
        f"sha256={digest[:12]}… 档位 {len(profiles)} 个、工具 {len(known)} 个"
        if not problems
        else "；".join(problems)
    )
    return _check("能力清单与档位一致", not problems, evidence)


def _check_script(args: argparse.Namespace) -> tuple[str, str, str]:
    provider = getattr(args, "provider", None) or os.environ.get(model_registry.ENV_PROVIDER, "")
    if provider != model_registry.MOCK_PROVIDER:
        return _check("mock 剧本可解析", None, f"provider={provider or '未指定'}，跳过剧本检查")
    script = getattr(args, "script", None) or os.environ.get(model_registry.ENV_SCRIPT)
    if not script:
        return _check("mock 剧本可解析", False, "mock 模式缺剧本：给 --script 或 BIOINFO_TEAM_MOCK_SCRIPT")
    try:
        parsed = load_script(script)
    except ModelConfigError as exc:
        return _check("mock 剧本可解析", False, str(exc))
    return _check("mock 剧本可解析", True, f"{parsed.path}（{len(parsed.entries)} 条 responses）")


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

    present_keys = _flatten_setting_keys(settings)
    unwired = sorted(key for key in present_keys if key not in WIRED_SETTING_KEYS)
    checks.append(_check(
        "配置键已接线",
        True if not unwired else None,
        "全部接线" if not unwired else f"未接线（勿依赖）：{unwired}",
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

    checks.append(_check_capabilities(manifest))

    state_dir = resolve_state_dir(args, settings)
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        probe = state_dir / ".doctor-probe"
        probe.write_text("ok\n", encoding="utf-8")
        probe.unlink()
        checks.append(_check("状态目录可写", True, str(state_dir)))
    except OSError as exc:
        checks.append(_check("状态目录可写", False, f"{state_dir}：{exc}"))

    try:
        store = checkpointer.open_store(state_dir)
        try:
            db_path = store.path
        finally:
            store.close()
        checks.append(_check("checkpoints 可写（WAL）", True, f"{db_path}"))
    except checkpointer.CheckpointError as exc:
        checks.append(_check("checkpoints 可写（WAL）", False, str(exc).splitlines()[0]))

    # P2 新增两项：审核库（独立文件）可写、审核读黑名单生效
    try:
        audit_store = checkpointer.open_audit_store(state_dir)
        try:
            audit_path = audit_store.path
        finally:
            audit_store.close()
        info = checkpointer.audit_db_info(state_dir)
        checks.append(_check(
            "审核库可写（独立文件）",
            True,
            f"{audit_path}（{info.get('threads', 0)} 个 thread，{info.get('size', 0)} 字节）",
        ))
    except checkpointer.CheckpointError as exc:
        checks.append(_check("审核库可写（独立文件）", False, str(exc).splitlines()[0]))

    from bioinfo_team.audit import independence

    # 探针和审核员用的是同一个函数（含规范化），四个绕过形式都要被拒
    probes = {
        "reports/执行体_stage1.md": "reports/",
        "./reports/stage1.md": "reports/（带 ./）",
        "reports": "reports（目录）",
        "reports/../reports/stage1.md": "reports/（带 ..）",
        "supervisor/派活-stage1.md": "supervisor/",
        "inputs/notes.md": "inputs/（允许）",
    }
    results: list[str] = []
    blacklist_ok = True
    for path, label in probes.items():
        decision = independence.check_read(path)
        expect_allow = label.endswith("（允许）")
        if decision.allowed != expect_allow:
            blacklist_ok = False
        results.append(f"{label} → {'allow' if decision.allowed else decision.rule}")
    checks.append(_check("审核读黑名单生效（含规范化）", blacklist_ok, "；".join(results)))

    # 两库必须成对（双向，NF-1 / NF-6）：
    # stale = 审核库有、主库没有；missing = 主库台账有、审核库没有
    try:
        store = checkpointer.open_store(state_dir)
        try:
            main_values = checkpointer.all_main_values(store.saver)
        finally:
            store.close()
        report = checkpointer.audit_consistency(state_dir, main_values)
        stale, missing = report["stale"], report["missing"]
        if not stale and not missing:
            detail = "双向一致（无 stale、无缺失）"
        else:
            parts = []
            if stale:
                parts.append(f"{len(stale)} 个审核 thread 在主库找不到对应 run（首个 {stale[0]}）")
            if missing:
                parts.append(
                    f"{len(missing)} 条台账找不到审核存档（首个 {missing[0]}）→ 需要重审，"
                    f"不能当成已审过"
                )
            detail = "；".join(parts) + "。两库要一起备份/重建"
        checks.append(_check("审核库与主库一致（双向）", not stale and not missing, detail))
    except checkpointer.CheckpointError as exc:  # pragma: no cover
        checks.append(_check("审核库与主库一致（双向）", None, str(exc).splitlines()[0]))

    checks.append(_check_script(args))

    secrets = _expand(settings.get("paths", {}).get("secrets_file", "~/.config/bioinfo-team/secrets.toml"))
    if not secrets.is_file():
        checks.append(_check("凭据文件（缺则 warn）", None, f"未找到 {secrets}；真实 provider 前补齐"))
    else:
        mode = oct(secrets.stat().st_mode & 0o777)
        checks.append(_check("凭据文件（缺则 warn）", True if mode == "0o600" else None, f"{secrets} mode={mode}"))

    missing_deps = [name for name in ("langgraph", "langchain_core") if importlib.util.find_spec(name) is None]
    checks.append(_check(
        "运行依赖已安装",
        not missing_deps,
        "全部已安装" if not missing_deps else f"缺 {missing_deps}（在本地 conda 环境里安装）",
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
    print("结论：通过（WARN 项不阻断，但需在接真模型前补齐）")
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
    print("模型槽位与工具档位：" + "、".join(
        f"{role}={manifest['roles'][role]['model_slot']}/{manifest['roles'][role].get('tools_profile', '?')}"
        for role in roles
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
    print(f"<!-- bundle_hash={bundle.hash} role={bundle.role} type={bundle.project_type} "
          f"sections={len(bundle.segments)} trims={len(bundle.trims)} -->", file=sys.stderr)
    return EXIT_OK


def _find_stored_bundle(state_dir: Path, role: str, ptype: str, hash_value: str | None) -> Path:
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


# --------------------------------------------------------------------------- run / resume


def _build_context(args: argparse.Namespace, settings: dict, *, mode: str):
    repo_root = resolve_repo_root(args, settings)
    state_dir = resolve_state_dir(args, settings)
    project_type = getattr(args, "type", None) or ""
    if project_type not in PROJECT_TYPES:
        raise runner.UsageError(f"--type 必须是 {'/'.join(PROJECT_TYPES)}，收到 {project_type!r}")
    return runner.RunContext.build(
        project_root=args.root,
        project_name=args.project,
        project_type=project_type,
        provider=getattr(args, "provider", None),
        script_path=getattr(args, "script", None),
        state_dir=state_dir,
        repo_root=repo_root,
        manifest_path=resolve_manifest(args, settings),
        mode=mode,
        force=bool(getattr(args, "force", False)),
        crash_after=os.environ.get("BIOINFO_TEAM_CRASH_AFTER"),
        refs_path=getattr(args, "refs", None),
        reference_dir=getattr(args, "reference", None),
        audit_settings=settings.get("audit") or {},
        pilot_config_path=getattr(args, "pilot_config", None),
    )


def _report(result: runner.RunResult, as_json: bool) -> int:
    budget = result.llm_budget
    remaining = max(0, budget - len(result.llm_calls)) if budget else None
    if as_json:
        print(json.dumps(
            {
                "thread_id": result.thread_id,
                "exit_code": result.exit_code,
                "blocked": result.blocked,
                "awaiting_gate": bool(getattr(result, "awaiting_gate", False)),
                "pending_gate": getattr(result, "pending_gate", None),
                "message": result.message,
                "report_paths": result.state.get("report_paths", {}),
                "artifacts": len(result.state.get("artifacts") or []),
                "blockers": [item for item in result.state.get("blockers", []) if not item.startswith("ambiguity:")],
                "llm_calls": result.llm_calls,
                "llm_budget": budget,
                "llm_remaining": remaining,
            },
            ensure_ascii=False,
            indent=2,
        ))
    else:
        if result.message:
            print(result.message, file=sys.stderr)
        if getattr(result, "awaiting_gate", False) and result.pending_gate:
            print(f"待放行门禁：{result.pending_gate.get('kind', '')}｜问题：{result.pending_gate.get('question', '')}")
        print(f"thread_id={result.thread_id} 退出码={result.exit_code} "
              f"{'（门禁暂停）' if result.awaiting_gate else ('（阻断）' if result.blocked else '')}")
        for kind, path in (result.state.get("report_paths") or {}).items():
            print(f"  {kind}: {path}")
        artifacts = result.state.get("artifacts") or []
        print(f"  artifacts: {len(artifacts)}")
        if result.llm_calls:
            print(f"  LLM 调用：{len(result.llm_calls)} 次（预算 {budget or '不限'}，余 {remaining}）")
            for call in result.llm_calls:
                print(f"    - {call['node']:<24} {call['status']:<12} "
                      f"token={call.get('total_tokens')} 耗时={call['latency_s']}s")
        elif result.llm_budget:
            print(f"  LLM 调用：0 次（预算 {budget}）")
    return result.exit_code


def cmd_run(args: argparse.Namespace) -> int:
    settings = load_settings(getattr(args, "settings", None))
    try:
        if not args.project:
            raise runner.UsageError("run 必须给 --project 项目名")
        if not args.root:
            raise runner.UsageError("run 必须给 --root 项目目录")
        ctx = _build_context(args, settings, mode="fresh")
    except (runner.UsageError, ModelConfigError) as exc:
        print(f"[run] {exc}", file=sys.stderr)
        return EXIT_USAGE

    try:
        thread_id = runner.resolve_run_thread(
            ctx.state_dir, ctx.project_name, bool(args.new_run), ctx.project_root
        )
    except checkpointer.CheckpointError as exc:
        print(f"[run] {exc}", file=sys.stderr)
        return EXIT_FAIL

    result = runner.execute(ctx, thread_id=thread_id, resume=False)
    return _report(result, bool(args.json))


def cmd_resume(args: argparse.Namespace) -> int:
    settings = load_settings(getattr(args, "settings", None))
    try:
        repo_root = resolve_repo_root(args, settings)
        state_dir = resolve_state_dir(args, settings)
    except SystemExit as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_USAGE

    if not args.project:
        print("[resume] 必须给 --project 项目名", file=sys.stderr)
        return EXIT_USAGE

    try:
        store = checkpointer.open_store(state_dir)
        try:
            thread_id = runner.find_thread(store, args.project)
        finally:
            store.close()
    except checkpointer.CheckpointError as exc:
        print(f"[resume] {exc}", file=sys.stderr)
        return EXIT_FAIL
    if not thread_id:
        print(f"[resume] 找不到 {args.project} 的存档（{state_dir}）；先跑 run", file=sys.stderr)
        return EXIT_USAGE

    try:
        snapshot = runner.peek_state(state_dir, thread_id)
    except checkpointer.CheckpointError as exc:
        print(f"[resume] {exc}", file=sys.stderr)
        return EXIT_FAIL
    project_info = snapshot.get("project") or {}

    root = args.root or project_info.get("root")
    project_type = args.type or project_info.get("type") or ""
    if not root:
        print(f"[resume] 存档里没有项目根信息（{thread_id}），请用 --root 指定", file=sys.stderr)
        return EXIT_USAGE
    args.root = root
    args.type = project_type
    if getattr(args, "redo_report", False):
        # 重写报告必然覆盖同名文件；提前把 force 打开，别等节点写盘时才撞冲突
        args.force = True

    try:
        gate_answer = _gate_answer_from_args(args)
    except ValueError as exc:
        print(f"[resume] 门禁答复参数不合法：{exc}", file=sys.stderr)
        return EXIT_USAGE
    if gate_answer is not None and getattr(args, "redo_report", False):
        print("[resume] --redo-report 与门禁答复不能同时使用", file=sys.stderr)
        return EXIT_USAGE

    try:
        ctx = _build_context(args, settings, mode="resume")
    except (runner.UsageError, ModelConfigError) as exc:
        print(f"[resume] {exc}", file=sys.stderr)
        return EXIT_USAGE

    result = runner.execute(
        ctx,
        thread_id=thread_id,
        resume=True,
        redo_report=bool(getattr(args, "redo_report", False)),
        gate_answer=gate_answer,
    )
    return _report(result, bool(args.json))


def _parse_answer_pairs(pairs: list[str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for pair in pairs or []:
        if "=" not in str(pair):
            raise ValueError(f"--answer 需要写成 歧义项=选定口径，收到 {pair!r}")
        key, value = str(pair).split("=", 1)
        if not key.strip() or not value.strip():
            raise ValueError(f"--answer 的键和值都不能为空：{pair!r}")
        out[key.strip()] = value.strip()
    return out


def _gate_answer_from_args(args: argparse.Namespace) -> dict[str, Any] | None:
    """把 CLI 门禁参数收敛成 gate_answer；完全没给门禁参数时返回 None。"""
    raw_json = getattr(args, "gate_answer", None)
    decision = getattr(args, "decision", None)
    rationale = getattr(args, "rationale", None)
    pairs = getattr(args, "gate_options", None)
    if not any([raw_json, decision, rationale, pairs]):
        return None
    answers = _parse_answer_pairs(pairs)
    if raw_json:
        try:
            data = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            raise ValueError(f"--gate-answer 不是合法 JSON：{exc.msg}") from exc
        if not isinstance(data, dict):
            raise ValueError("--gate-answer 必须是 JSON 对象")
        if decision:
            data["decision"] = decision
        if rationale:
            data["rationale"] = rationale
        if answers:
            merged = dict(data.get("ambiguity_answers") or {})
            merged.update(answers)
            data["ambiguity_answers"] = merged
        if not data.get("decision"):
            raise ValueError("--gate-answer 里必须有 decision（或用 --decision 指定）")
        return data
    if not decision:
        raise ValueError("给了 --rationale/--answer 时必须同时明确 --decision（approve/reject/revise）")
    result: dict[str, Any] = {"decision": decision}
    if rationale:
        result["rationale"] = rationale
    if answers:
        result["ambiguity_answers"] = answers
    return result


# --------------------------------------------------------------------------- status


def _print_status(data: dict) -> None:
    print(f"thread_id：{data['thread_id']}（run {data.get('run_no', 1)}）")
    print(f"模式：{data['mode'] or '（无存档）'}｜provider：{data['provider'] or '（无）'}")
    print(f"检查点数：{data['checkpoints']}｜最后节点：{data['last_node']}")
    print(f"游标：{data['cursor']}/{data['stages_total']}")
    if data["stages"]:
        print("阶段：")
        for row in data["stages"]:
            print(f"  - {row['stage_id']}：status={row['status']} round={row['round']} "
                  f"audit_round={row.get('audit_round', 0)} last_verdict={row.get('last_verdict') or '—'}")
    else:
        print("阶段：（计划还没出来）")
    if data.get("audit_state") == "missing":
        print("审核存档：缺失（主库台账有记录、审核库找不到 thread）→ 需要重审")
    if data["report_paths"]:
        print("报告路径：")
        for kind, path in data["report_paths"].items():
            print(f"  - {kind}: {path}")
    else:
        print("报告路径：（无）")
    print(f"artifacts：{data['artifacts']}｜model_calls：{data['model_calls']}")
    print(f"审核：{data.get('audit_runs', 0)} 轮台账｜终审结论：{data.get('final_verdict') or '—'}"
          f"｜返工次数：{data.get('rework_count', 0)}（family={data.get('rework_family') or '—'}）")
    print(f"审核库：{data.get('audit_db_path', '')}（{data.get('audit_db_size', 0)} 字节，"
          f"本轮 {data.get('audit_threads', 0)} 个 thread / 全库 {data.get('audit_threads_total', 0)} 个）")
    history = data.get("blocker_history") or []
    if history:
        print("历史 blocker（已 resolved，不计入退出码）：")
        for item in history:
            mark = "已解决" if item.get("resolved") else "未解决"
            print(f"  - {item.get('code')}｜{mark}｜{item.get('resolved_at') or '—'}"
                  f"｜{item.get('resolved_reason') or '—'}")
    print(f"blockers：{data['blockers'] or '（无）'}")
    print(f"待确认：{data['pending_questions'] or '（无）'}")
    if data.get("awaiting_gate"):
        gate = data.get("pending_gate") or {}
        print(f"人工门禁：暂停中（{gate.get('kind', '')}）｜问题：{gate.get('question', '')}")
        print("  放行示例：resume --project <项目名> --decision approve --rationale '确认口径'")
    print(f"recursion_limit：{data['recursion_limit']}，已用 {data['recursion_used']}，余 {data['recursion_left']}")


def cmd_status(args: argparse.Namespace) -> int:
    settings = load_settings(getattr(args, "settings", None))
    state_dir = resolve_state_dir(args, settings)

    if args.all:
        try:
            threads = runner.all_project_threads(state_dir)
        except checkpointer.CheckpointError as exc:
            print(f"[status] {exc}", file=sys.stderr)
            return EXIT_FAIL
        rows = [runner.status_dict(thread, state_dir=state_dir) for thread in threads]
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        elif not rows:
            print(f"{state_dir} 下没有任何项目存档")
        else:
            for row in rows:
                print("-" * 60)
                _print_status(row)
        return EXIT_OK

    if not args.project:
        print("[status] 需要 --project 项目名（或用 --all 看全部）", file=sys.stderr)
        return EXIT_USAGE

    try:
        store = checkpointer.open_store(state_dir)
        try:
            thread_id = runner.find_thread(store, args.project)
        finally:
            store.close()
    except checkpointer.CheckpointError as exc:
        print(f"[status] {exc}", file=sys.stderr)
        return EXIT_FAIL
    if not thread_id:
        print(f"[status] 找不到 {args.project} 的存档（{state_dir}）", file=sys.stderr)
        return EXIT_USAGE

    try:
        data = runner.status_dict(thread_id, state_dir=state_dir)
    except checkpointer.CheckpointError as exc:
        print(f"[status] {exc}", file=sys.stderr)
        return EXIT_FAIL
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        _print_status(data)
    return EXIT_OK


# --------------------------------------------------------------------------- model


def cmd_model_smoke(args: argparse.Namespace) -> int:
    """最小连通：只发一次 chat，输出状态/耗时/usage，绝不打印 prompt 与回复正文。"""
    import time
    from urllib.parse import urlsplit

    from bioinfo_team.models.base import ChatRequest, ModelError

    try:
        resolved = model_registry.resolve_model(getattr(args, "provider", None))
        if resolved.provider == model_registry.MOCK_PROVIDER:
            print("[model smoke] mock 不做连通测试（mock 永不联网）", file=sys.stderr)
            return EXIT_USAGE
        model = resolved.build()
    except ModelConfigError as exc:
        print(f"[model smoke] {exc}", file=sys.stderr)
        return EXIT_USAGE

    request = ChatRequest(
        node="smoke",
        slot="supervisor",
        stage_id="",
        round=0,
        turn=1,
        messages=[{"role": "user", "content": "只回复两个字：收到"}],
    )
    started = time.monotonic()
    try:
        response = model.chat(request)
    except ModelError as exc:
        elapsed = time.monotonic() - started
        print(f"[model smoke] status=FAIL 耗时={elapsed:.2f}s 原因={exc}", file=sys.stderr)
        return EXIT_FAIL
    elapsed = time.monotonic() - started

    host = urlsplit(getattr(model.config, "base_url", "")).netloc
    usage = response.usage or {}
    payload = {
        "status": "OK",
        "provider": response.provider,
        "model": response.model,
        "endpoint": host,
        "latency_s": round(elapsed, 2),
        "usage": usage,
        "response_chars": len(response.text),
        "tool_calls": len(response.tool_calls),
    }
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"status=OK provider={payload['provider']} model={payload['model']} endpoint={host}")
        print(f"耗时={payload['latency_s']}s 回复长度={payload['response_chars']} 字 工具调用={payload['tool_calls']} 次")
        print(f"usage={json.dumps(usage, ensure_ascii=False) if usage else '（端点没给）'}")
    return EXIT_OK


# --------------------------------------------------------------------------- graph


def cmd_graph(args: argparse.Namespace) -> int:
    if getattr(args, "audit", False):
        sys.stdout.write(graph_main.audit_mermaid())
        return EXIT_OK
    if args.mermaid:
        sys.stdout.write(graph_main.mermaid())
        return EXIT_OK
    print(json.dumps(graph_main.graph_spec(), ensure_ascii=False, indent=2))
    return EXIT_OK


# --------------------------------------------------------------------------- audit（只读）


def _audit_rows(state: dict, args: argparse.Namespace) -> list[dict]:
    rows = list(state.get("audit_runs") or [])
    family = getattr(args, "family", None)
    stage = getattr(args, "stage", None)
    round_no = getattr(args, "round_no", None)
    if family:
        rows = [item for item in rows if str(item.get("family")) == family]
    if stage:
        rows = [item for item in rows if str(item.get("stage_id")) == stage]
    if round_no is not None:
        rows = [item for item in rows if int(item.get("round", 0) or 0) == int(round_no)]
    return rows


def cmd_audit_show(args: argparse.Namespace, *, replay: bool = False) -> int:
    """只读打印审核台账：简报四键原样 + 结论 + findings + 报告路径 + 哈希 + thread_id。"""
    from bioinfo_team.audit import brief as brief_mod

    settings = load_settings(getattr(args, "settings", None))
    state_dir = resolve_state_dir(args, settings)
    if not args.project:
        print("[audit] 需要 --project 项目名", file=sys.stderr)
        return EXIT_USAGE
    try:
        store = checkpointer.open_store(state_dir)
        try:
            thread_id = runner.find_thread(store, args.project)
        finally:
            store.close()
        if not thread_id:
            print(f"[audit] 找不到 {args.project} 的存档（{state_dir}）", file=sys.stderr)
            return EXIT_USAGE
        state = runner.peek_state(state_dir, thread_id)
    except checkpointer.CheckpointError as exc:
        print(f"[audit] {exc}", file=sys.stderr)
        return EXIT_FAIL

    rows = _audit_rows(state, args)
    if not rows:
        print("[audit] 没有匹配的审核记录", file=sys.stderr)
        return EXIT_USAGE

    root = (state.get("project") or {}).get("root") or ""
    exit_code = EXIT_OK
    for index, row in enumerate(rows):
        if index:
            print("-" * 60)
        values = checkpointer.peek_audit_values(state_dir, str(row.get("thread_id", "")))
        print(f"审核：{row.get('family')}｜阶段 {row.get('stage_id') or '（全部）'}｜第 {row.get('round')} 轮")
        print(f"thread_id：{row.get('thread_id')}")
        if not values:
            # NF-6：审核库没这条存档时，绝不打印"通过 / findings（无）"，必须说清缺失
            print("结论：（审核存档缺失，需重审）")
            print("findings：（审核存档缺失，无法展示）")
            print(f"台账里的结论（仅供参考，未被审核库证实）：{row.get('verdict')}")
            print(f"报告：{row.get('report_path')}（是否有内容见文件本身）")
            print(f"brief_sha256：{row.get('brief_sha256')}")
            print(f"checkpoint_id：{row.get('checkpoint_id')}")
            exit_code = EXIT_FAIL
            continue
        print(f"结论：{row.get('verdict')}")
        print(f"报告：{row.get('report_path')}")
        print(f"brief_sha256：{row.get('brief_sha256')}")
        print(f"prompt_hash：{row.get('prompt_hash')}")
        print(f"checkpoint_id：{row.get('checkpoint_id')}")
        brief_path = str(row.get("brief_path") or "")
        print(f"简报快照：{brief_path}")
        try:
            brief = brief_mod.load_snapshot(root, brief_path) if root and brief_path else {}
        except brief_mod.BriefError as exc:
            brief = {}
            print(f"  （快照读不出来：{exc}）")
        for key in brief_mod.BRIEF_KEYS:
            print(f"  {key} = {json.dumps(brief.get(key), ensure_ascii=False)}")
        findings = list(values.get("findings") or [])
        print("findings：" + ("（无）" if not findings else ""))
        for item in findings:
            print(f"  - {item}")
        blocked = list(values.get("blocked_reads") or [])
        if blocked:
            print("读被拒（blocked_read）：")
            for item in blocked:
                print(f"  - {item}")
        if replay:
            print("（replay 只读：不改写任何存档、不重跑审核）")
    return exit_code


def cmd_audit_replay(args: argparse.Namespace) -> int:
    """只读回放：与 show 同一份数据，只是把"这是历史存档"说清楚。"""
    if getattr(args, "stage", None) is None and getattr(args, "round_no", None) is None:
        print("[audit replay] 需要 --stage 与 --round 定位一轮审核", file=sys.stderr)
        return EXIT_USAGE
    return cmd_audit_show(args, replay=True)


# --------------------------------------------------------------------------- gate（M2-lite）


def cmd_gate(args: argparse.Namespace) -> int:
    """查看当前挂起的门禁与历史；给 --decision 等参数时提交人工答复并续跑。"""
    answer_flags = any([
        getattr(args, "gate_answer", None),
        getattr(args, "decision", None),
        getattr(args, "rationale", None),
        getattr(args, "gate_options", None),
    ])
    if answer_flags:
        args.redo_report = False
        return cmd_resume(args)

    settings = load_settings(getattr(args, "settings", None))
    state_dir = resolve_state_dir(args, settings)
    if not args.project:
        print("[gate] 需要 --project 项目名", file=sys.stderr)
        return EXIT_USAGE
    try:
        store = checkpointer.open_store(state_dir)
        try:
            thread_id = runner.find_thread(store, args.project)
        finally:
            store.close()
    except checkpointer.CheckpointError as exc:
        print(f"[gate] {exc}", file=sys.stderr)
        return EXIT_FAIL
    if not thread_id:
        print(f"[gate] 找不到 {args.project} 的存档（{state_dir}）", file=sys.stderr)
        return EXIT_USAGE

    try:
        data = runner.status_dict(thread_id, state_dir=state_dir)
    except checkpointer.CheckpointError as exc:
        print(f"[gate] {exc}", file=sys.stderr)
        return EXIT_FAIL
    out = {
        "thread_id": thread_id,
        "awaiting_gate": data.get("awaiting_gate", False),
        "pending_gate": data.get("pending_gate"),
        "gates": data.get("gates") or [],
        "finished": data.get("finished", False),
        "blocked": data.get("blocked", False),
    }
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        if out["awaiting_gate"] and out["pending_gate"]:
            gate = out["pending_gate"]
            print(f"当前挂起门禁：{gate.get('kind', '')}（gate_id={gate.get('gate_id', '')}）")
            print(f"  问题：{gate.get('question', '')}")
            if gate.get("evidence"):
                print(f"  依据：{gate.get('evidence')}")
            print(f"  建议：{gate.get('recommendation', '')}")
            print("  答复方式：resume --decision approve|reject|revise --rationale '...' [--answer 项=值]")
        else:
            print("当前没有挂起的人工门禁。")
        if out["gates"]:
            print("历史门禁记录：")
            for item in out["gates"]:
                print(f"  - {item.get('gate_id')}｜结论={item.get('answer') or '—'}｜轮次={item.get('round', 1)}")
    return EXIT_OK


# --------------------------------------------------------------------------- 入口


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bioinfo-team",
        description="codebuddy-Agents LangGraph 移植（P1：执行体闭环 + mock 模型）",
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

    run = sub.add_parser("run", help="跑一个项目（P1 只支持 mock）")
    run.add_argument("--project", required=False, help="项目名（thread_id 用）")
    run.add_argument("--root", required=False, help="项目目录（只读输入 + 三个可写子目录）")
    run.add_argument("--type", required=False, choices=PROJECT_TYPES, help="项目类型")
    run.add_argument("--provider", help="mock（P1 只支持 mock）")
    run.add_argument("--script", help="mock 剧本路径（默认取 BIOINFO_TEAM_MOCK_SCRIPT）")
    run.add_argument("--refs", help="候选参考文件清单（每行一个相对项目根的路径），供真模型挑 baseline_refs")
    run.add_argument("--reference", help="参考项目目录（终审的期望交付清单来源，读 <参考项目>/deliverable/）")
    run.add_argument("--new-run", dest="new_run", action="store_true", help="另起一轮（thread_id 加 #n）")
    run.add_argument("--force", action="store_true", help="报告同名不同内容时允许覆盖")
    run.add_argument("--json", action="store_true", help="JSON 输出")
    run.add_argument("--pilot-config", dest="pilot_config", help="M3 试点配置 TOML（也可用环境变量 BIOINFO_TEAM_PILOT_CONFIG）")

    resume = sub.add_parser("resume", help="从存档继续")
    resume.add_argument("--project", required=False)
    resume.add_argument("--root")
    resume.add_argument("--type", choices=PROJECT_TYPES)
    resume.add_argument("--provider")
    resume.add_argument("--script")
    resume.add_argument("--refs")
    resume.add_argument("--reference", help="参考项目目录（终审的期望交付清单来源）")
    resume.add_argument("--pilot-config", dest="pilot_config", help="M3 试点配置 TOML（也可用环境变量 BIOINFO_TEAM_PILOT_CONFIG）")
    resume.add_argument(
        "--redo-report",
        action="store_true",
        help="只重写收工报告（不重跑任何阶段）；用于补齐/修正 reports/工作报告.md",
    )
    resume.add_argument("--force", action="store_true")
    resume.add_argument("--json", action="store_true")
    resume.add_argument("--decision", help="人工门禁决定：approve（放行）/ reject（拒绝终止）/ revise（修改后重过门禁）")
    resume.add_argument("--rationale", help="人工放行/拒绝的理由说明")
    resume.add_argument(
        "--answer", dest="gate_options", action="append", default=None,
        metavar="歧义项=口径", help="指定歧义项的选定口径（可重复传多次）",
    )
    resume.add_argument("--gate-answer", help="完整门禁答复 JSON 对象字符串（高级用法）")

    status = sub.add_parser("status", help="看存档状态（只读）")
    status.add_argument("--project")
    status.add_argument("--all", action="store_true")
    status.add_argument("--json", action="store_true")

    g = sub.add_parser("graph", help="输出图结构")
    g.add_argument("--mermaid", action="store_true", help="输出 mermaid 文本")
    g.add_argument("--audit", action="store_true", help="输出两张审核子图（P2）的 mermaid 文本")

    audit = sub.add_parser("audit", help="审核台账（只读）")
    audit_sub = audit.add_subparsers(dest="audit_command", required=True)
    audit_show = audit_sub.add_parser("show", help="打印某项目（可筛阶段/轮次/族）的审核记录")
    audit_show.add_argument("--project")
    audit_show.add_argument("--stage")
    audit_show.add_argument("--round", dest="round_no", type=int)
    audit_show.add_argument("--family", choices=["step", "final"])
    audit_replay = audit_sub.add_parser("replay", help="只读回放某轮审核的存档摘要")
    audit_replay.add_argument("--project")
    audit_replay.add_argument("--stage")
    audit_replay.add_argument("--round", dest="round_no", type=int)
    audit_replay.add_argument("--family", choices=["step", "final"])

    model = sub.add_parser("model", help="模型连通（P1.5）")
    model_sub = model.add_subparsers(dest="model_command", required=True)
    smoke = model_sub.add_parser("smoke", help="发一次 chat 看连通，不打印正文")
    smoke.add_argument("--provider", help="覆盖 provider（默认取环境变量或 models.toml）")
    smoke.add_argument("--json", action="store_true", help="JSON 输出")

    gate = sub.add_parser("gate", help="查看当前挂起的人工门禁（只读），或携带 --decision 提交门禁答复并续跑")
    gate.add_argument("--project", required=False)
    gate.add_argument("--root")
    gate.add_argument("--type", choices=PROJECT_TYPES)
    gate.add_argument("--provider")
    gate.add_argument("--script")
    gate.add_argument("--refs")
    gate.add_argument("--reference", help="参考项目目录（终审的期望交付清单来源）")
    gate.add_argument("--force", action="store_true")
    gate.add_argument("--json", action="store_true")
    gate.add_argument("--decision", help="approve / reject / revise")
    gate.add_argument("--rationale", help="放行/拒绝理由")
    gate.add_argument("--answer", dest="gate_options", action="append", default=None, metavar="歧义项=口径")
    gate.add_argument("--gate-answer", help="完整门禁答复 JSON 对象字符串")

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
    if args.command == "run":
        return cmd_run(args)
    if args.command == "resume":
        return cmd_resume(args)
    if args.command == "status":
        return cmd_status(args)
    if args.command == "graph":
        return cmd_graph(args)
    if args.command == "audit":
        if args.audit_command == "show":
            return cmd_audit_show(args)
        if args.audit_command == "replay":
            return cmd_audit_replay(args)
    if args.command == "model":
        if args.model_command == "smoke":
            return cmd_model_smoke(args)
    if args.command == "gate":
        return cmd_gate(args)
    parser.error("未知命令")
    return EXIT_USAGE


if __name__ == "__main__":
    raise SystemExit(main())

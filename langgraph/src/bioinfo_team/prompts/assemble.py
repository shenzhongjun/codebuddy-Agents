"""手册装配器（P0-03）：把 agents/ 与 skills/ 装配成某个角色 + 项目类型的 system prompt。

三条硬约束（违反即视为缺陷）：

1. **正文零复制**：本模块只读仓库源文件，不保存任何手册副本；渲染结果只允许写到
   `~/work/team-state/prompts/<hash>/`（由 runtime.cli 负责落盘）。
2. **裁剪只按小节标题白名单**：排除项由 `manifest.toml` 逐条列出标题文本；
   不写关键词启发式、不按行号、不按字数截断。声明了却找不到标题 → 直接失败。
3. **缺文件即失败**：任何源文件缺失/不可读/越出仓库根 → 抛 AssemblyError，
   绝不产出残缺 bundle。

渲染顺序固定：角色定义（agents/*.md 正文）→ 协作协议（按角色开关）→ 角色手册（skills/*/SKILL.md）。
每段前加 `<!-- src: <相对路径> §<小节标题> -->` 标记，便于回指源文件。
YAML frontmatter（name/description/tools/model/skills）属 CLI 侧元数据，不进入 prompt；
它仍参与哈希（哈希吃整份文件字节）。
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import hashing

DEFAULT_MANIFEST = Path(__file__).with_name("manifest.toml")

HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(\S.*?)[ \t]*$")
MARKER_RE = re.compile(r"^<!-- src: (.+?) §(.+?) -->[ \t]*$")

PREAMBLE_TITLE = "_preamble"


class AssemblyError(RuntimeError):
    """装配失败（缺文件、清单不一致、角色/类型不可生成等）。"""


# --------------------------------------------------------------------------- 解析


@dataclass
class Section:
    level: int
    title: str
    marks: str = "#"
    body: list[str] = field(default_factory=list)
    children: list["Section"] = field(default_factory=list)

    @property
    def heading_line(self) -> str:
        return f"{self.marks} {self.title}"

    def all_titles(self) -> set[str]:
        titles = {self.title}
        for child in self.children:
            titles |= child.all_titles()
        return titles


@dataclass
class Segment:
    src: str
    title: str
    text: str


@dataclass
class RenderedBundle:
    role: str
    project_type: str
    manifest_path: str
    manifest_version: int
    manifest_sha256: str
    segments: list[Segment]
    trims: list[dict[str, object]]
    sources: list[tuple[str, bytes]]
    bundle_text: str
    hash: str
    repo_root: Path

    @property
    def bundle_sha256(self) -> str:
        return hashing.sha256_bytes(self.bundle_text.encode("utf-8"))

    def section_titles(self, src: str) -> list[str]:
        return [seg.title for seg in self.segments if seg.src == src]

    def contains(self, needle: str) -> bool:
        return needle in self.bundle_text


def split_frontmatter(text: str) -> tuple[str, str]:
    """剥离 YAML frontmatter，返回 (frontmatter_text, body_text)。"""
    if not text.startswith("---"):
        return "", text
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return "", text
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            return "".join(lines[: idx + 1]), "".join(lines[idx + 1:])
    return "", text


def parse_sections(body: str) -> tuple[list[str], list[Section]]:
    """按 ATX 标题切小节；代码围栏内的 `#` 行不算标题。"""
    roots: list[Section] = []
    stack: list[Section] = []
    preamble: list[str] = []
    fence: str | None = None

    def target() -> list[str]:
        return stack[-1].body if stack else preamble

    for raw_line in body.splitlines(keepends=True):
        line = raw_line if raw_line.endswith("\n") else raw_line + "\n"
        stripped = line.lstrip()
        if fence is None and (stripped.startswith("```") or stripped.startswith("~~~")):
            fence = stripped[:3]
            target().append(line)
            continue
        if fence is not None:
            if stripped.startswith(fence):
                fence = None
            target().append(line)
            continue
        match = HEADING_RE.match(line.rstrip("\n"))
        if match:
            section = Section(level=len(match.group(1)), title=match.group(2), marks=match.group(1))
            while stack and stack[-1].level >= section.level:
                stack.pop()
            (stack[-1].children if stack else roots).append(section)
            stack.append(section)
            continue
        target().append(line)
    return preamble, roots


# --------------------------------------------------------------------------- 清单


def load_manifest(path: Path | None = None) -> dict:
    path = Path(path) if path is not None else DEFAULT_MANIFEST
    try:
        with open(path, "rb") as fh:
            data = tomllib.load(fh)
    except FileNotFoundError as exc:
        raise AssemblyError(f"装配清单不存在：{path}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise AssemblyError(f"装配清单无法解析：{path}：{exc}") from exc
    _validate_manifest(data, path)
    return data


def _validate_manifest(data: dict, path: Path) -> None:
    if "roles" not in data or not isinstance(data["roles"], dict) or not data["roles"]:
        raise AssemblyError(f"装配清单缺少 [roles.*]：{path}")
    if "types" not in data or not data["types"]:
        raise AssemblyError(f"装配清单缺少 types：{path}")
    known_types = set(data["types"])
    for role_name, role in data["roles"].items():
        for required in ("agent", "skill", "protocol", "model_slot", "types"):
            if required not in role:
                raise AssemblyError(f"角色 {role_name} 缺少字段 {required}（{path}）")
        unknown = set(role["types"]) - known_types
        if unknown:
            raise AssemblyError(f"角色 {role_name} 的 types 含未知取值：{sorted(unknown)}")
        trims = role.get("trim", {})
        for ptype in trims:
            if ptype not in role["types"]:
                raise AssemblyError(
                    f"角色 {role_name} 的 trim.{ptype} 不在其 types 内（{path}）"
                )
        for ptype, rule in trims.items():
            if "exclude" not in rule or not isinstance(rule["exclude"], list):
                raise AssemblyError(f"角色 {role_name} trim.{ptype} 缺少 exclude 列表")


# --------------------------------------------------------------------------- 装配


def _resolve_source(repo_root: Path, rel_path: str) -> Path:
    candidate = (repo_root / rel_path).resolve()
    root = repo_root.resolve()
    if root != candidate and root not in candidate.parents:
        raise AssemblyError(f"源文件越出仓库根：{rel_path}（root={root}）")
    if not candidate.is_file():
        raise AssemblyError(f"源文件缺失：{repo_root / rel_path}")
    return candidate


def _present_titles(text: str) -> set[str]:
    _frontmatter, body = split_frontmatter(text)
    _preamble, roots = parse_sections(body)
    present: set[str] = set()
    for root in roots:
        present |= root.all_titles()
    return present


def _subtree_titles(section: Section) -> list[str]:
    """被整棵子树带走的子小节标题（不含 section 自己），按文档顺序。"""
    titles: list[str] = []
    for child in section.children:
        titles.append(child.title)
        titles.extend(_subtree_titles(child))
    return titles


def _render_file(rel_path: str, text: str, exclude: set[str],
                 ptype: str) -> tuple[list[Segment], list[dict[str, object]]]:
    _frontmatter, body = split_frontmatter(text)
    preamble, roots = parse_sections(body)

    segments: list[Segment] = []
    trims: list[dict[str, object]] = []

    if preamble and "".join(preamble).strip():
        segments.append(Segment(src=rel_path, title=PREAMBLE_TITLE,
                                text="".join(preamble).strip("\n")))

    def walk(section: Section) -> None:
        if section.title in exclude:
            # F3：provenance 必须能回答"删了哪些小节"，子树被带走时把子标题一起记下来
            trims.append({
                "source": rel_path,
                "heading": section.title,
                "rule": f"trim.{ptype}",
                "removed_titles": _subtree_titles(section),
            })
            return
        text_out = (section.heading_line + "\n" + "".join(section.body)).strip("\n")
        segments.append(Segment(src=rel_path, title=section.title, text=text_out))
        for child in section.children:
            walk(child)

    for root in roots:
        walk(root)
    return segments, trims


def assemble(role: str, project_type: str, *, repo_root: Path,
             manifest_path: Path | None = None) -> RenderedBundle:
    manifest_path = Path(manifest_path) if manifest_path is not None else DEFAULT_MANIFEST
    repo_root = Path(repo_root)
    manifest = load_manifest(manifest_path)
    manifest_bytes = manifest_path.read_bytes()

    if role not in manifest["roles"]:
        raise AssemblyError(f"未知角色：{role}（可选：{sorted(manifest['roles'])}）")
    spec = manifest["roles"][role]
    if project_type not in manifest["types"]:
        raise AssemblyError(f"未知项目类型：{project_type}（可选：{manifest['types']}）")
    if project_type not in spec["types"]:
        reason = spec.get("unavailable_reason", "该角色未声明此项目类型")
        raise AssemblyError(f"角色 {role} 不支持项目类型 {project_type}：{reason}")

    trim_titles: list[str] = spec.get("trim", {}).get(project_type, {}).get("exclude", [])
    protocol_file = manifest.get("protocol_file")

    plan: list[str] = [spec["agent"], spec["skill"]]
    if spec["protocol"]:
        if not protocol_file:
            raise AssemblyError("装配清单声明了 protocol=true 但没给 protocol_file")
        plan.insert(1, protocol_file)  # 协议原样注入，不裁剪

    # 第一遍：读全部源文件（同时算出 hash 输入），并记录每份文件里有哪些小节标题
    loaded: list[tuple[str, bytes, str, set[str]]] = []
    sources: list[tuple[str, bytes]] = []
    for rel_path in plan:
        path = _resolve_source(repo_root, rel_path)
        data = path.read_bytes()
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise AssemblyError(f"源文件不是 UTF-8：{rel_path}") from exc
        sources.append((rel_path, data))
        loaded.append((rel_path, data, text, _present_titles(text)))

    # 裁剪项必须能在本角色的源文件里找到（手册改标题而清单没同步 → 直接失败）
    assignments: dict[str, set[str]] = {rel: set() for rel, _d, _t, _p in loaded}
    for title in trim_titles:
        owners = [rel for rel, _d, _t, present in loaded if title in present]
        if not owners:
            scanned = "、".join(rel for rel, _d, _t, _p in loaded)
            raise AssemblyError(
                f"裁剪规则失效：在 role={role}, type={project_type} 的源文件（{scanned}）中"
                f"找不到小节“{title}”。手册改了标题就必须同步改 manifest，不允许静默跳过。"
            )
        for rel in owners:
            assignments[rel].add(title)

    segments: list[Segment] = []
    trims: list[dict[str, object]] = []
    for rel_path, _data, text, _present in loaded:
        file_segments, file_trims = _render_file(rel_path, text, assignments[rel_path], project_type)
        segments.extend(file_segments)
        trims.extend(file_trims)


    chunks: list[str] = []
    for seg in segments:
        chunks.append(f"<!-- src: {seg.src} §{seg.title} -->\n")
        chunks.append(seg.text)
        chunks.append("\n\n")
    bundle_text = "".join(chunks)

    digest = hashing.bundle_hash(role, project_type, manifest_bytes, sources)
    return RenderedBundle(
        role=role,
        project_type=project_type,
        manifest_path=str(manifest_path),
        manifest_version=int(manifest.get("manifest_version", 0)),
        manifest_sha256=hashing.sha256_bytes(manifest_bytes),
        segments=segments,
        trims=trims,
        sources=sources,
        bundle_text=bundle_text,
        hash=digest,
        repo_root=repo_root,
    )


def _parent_map(text: str) -> dict[str, set[str]]:
    """标题 → 它所有祖先标题，用来判断"保留某小节时要连带保留哪些父级"。"""
    _frontmatter, body = split_frontmatter(text)
    _preamble, roots = parse_sections(body)
    parents: dict[str, set[str]] = {}

    def walk(section: "Section", chain: list[str]) -> None:
        parents[section.title] = set(chain)
        for child in section.children:
            walk(child, chain + [section.title])

    for root in roots:
        walk(root, [])
    return parents


def assemble_brief(name: str, project_type: str, *, repo_root: Path,
                   manifest_path: Path | None = None) -> RenderedBundle:
    """裁剪档（brief）：只保留清单 `[briefs.<name>]` 里声明的文件与小节。

    用途：像"写工作报告小结"这种只需要格式与红线的节点，不该带着整份主管手册去请求——
    P1.6 实测 2.2 万 tokens 的 prompt 会撞上端点超时。
    裁剪仍只看清单里的小节标题（`keep`），`__all__` 表示整份保留；
    代码里不出现任何手册正文，声明了却找不到标题 → 直接失败。
    """
    manifest_path = Path(manifest_path) if manifest_path is not None else DEFAULT_MANIFEST
    repo_root = Path(repo_root)
    manifest = load_manifest(manifest_path)
    manifest_bytes = manifest_path.read_bytes()

    briefs = manifest.get("briefs") or {}
    if name not in briefs:
        raise AssemblyError(f"未知裁剪档：{name}（可选：{sorted(briefs)}）")
    spec = briefs[name]
    if project_type not in manifest["types"]:
        raise AssemblyError(f"未知项目类型：{project_type}（可选：{manifest['types']}）")
    entries = spec.get("sources") or []
    if not entries:
        raise AssemblyError(f"裁剪档 {name} 没有声明任何 sources")

    segments: list[Segment] = []
    trims: list[dict[str, object]] = []
    sources: list[tuple[str, bytes]] = []
    for entry in entries:
        rel_path = entry.get("file")
        keep = entry.get("keep")
        if not rel_path or not isinstance(keep, list) or not keep:
            raise AssemblyError(f"裁剪档 {name} 的 source 缺 file/keep：{entry}")
        path = _resolve_source(repo_root, rel_path)
        data = path.read_bytes()
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise AssemblyError(f"源文件不是 UTF-8：{rel_path}") from exc
        sources.append((rel_path, data))

        keep_all = "__all__" in keep
        present = _present_titles(text)
        if not keep_all:
            parents = _parent_map(text)
            missing = [title for title in keep if title not in parents]
            if missing:
                raise AssemblyError(
                    f"裁剪档 {name} 声明的小节在 {rel_path} 里找不到：{missing}；"
                    f"手册改标题就必须同步改 manifest，不允许静默跳过。"
                )
            # 保留项 + 它们的祖先（祖先只带自身正文，其余子小节仍被排除）
            needed: set[str] = set(keep)
            for title in keep:
                needed |= parents.get(title, set())
            exclude = {title for title in present if title not in needed}
        else:
            exclude = set()
        file_segments, file_trims = _render_file(rel_path, text, exclude, project_type)
        for item in file_trims:
            item["rule"] = f"brief.{name}"
        segments.extend(file_segments)
        trims.extend(file_trims)

    chunks: list[str] = []
    for seg in segments:
        chunks.append(f"<!-- src: {seg.src} §{seg.title} -->\n")
        chunks.append(seg.text)
        chunks.append("\n\n")
    bundle_text = "".join(chunks)

    role = f"brief:{name}"
    digest = hashing.bundle_hash(role, project_type, manifest_bytes, sources)
    return RenderedBundle(
        role=role,
        project_type=project_type,
        manifest_path=str(manifest_path),
        manifest_version=int(manifest.get("manifest_version", 0)),
        manifest_sha256=hashing.sha256_bytes(manifest_bytes),
        segments=segments,
        trims=trims,
        sources=sources,
        bundle_text=bundle_text,
        hash=digest,
        repo_root=repo_root,
    )


def build_provenance(bundle: RenderedBundle) -> dict:
    provenance = hashing.build_provenance(
        role=bundle.role,
        project_type=bundle.project_type,
        manifest_version=bundle.manifest_version,
        manifest_path=bundle.manifest_path,
        bundle_hash_value=bundle.hash,
        bundle_text=bundle.bundle_text.encode("utf-8"),
        sources=bundle.sources,
        trims=bundle.trims,
        repo_root=bundle.repo_root,
    )
    provenance["manifest"]["sha256"] = bundle.manifest_sha256
    return provenance


# --------------------------------------------------------------------------- 落盘 / 回读


def write_bundle(bundle: RenderedBundle, state_dir: Path) -> tuple[Path, bool]:
    """把 bundle 写入 <state_dir>/prompts/<hash>/，返回 (目录, 是否已存在)。"""
    target = Path(state_dir) / "prompts" / bundle.hash
    bundle_path = target / "bundle.md"
    provenance_path = target / "provenance.json"
    sources_path = target / "sources.txt"

    if target.exists():
        if bundle_path.is_file() and bundle_path.read_text(encoding="utf-8") == bundle.bundle_text:
            return target, True
        raise AssemblyError(
            f"哈希目录已存在但内容不一致：{target}。哈希相同却内容不同说明实现有 bug，停止落盘。"
        )

    target.mkdir(parents=True)
    bundle_path.write_text(bundle.bundle_text, encoding="utf-8")
    import json

    provenance_path.write_text(
        json.dumps(build_provenance(bundle), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    sources_path.write_text(
        "".join(f"{rel}\t{hashing.sha256_bytes(data)}\n" for rel, data in sorted(bundle.sources, key=lambda i: i[0])),
        encoding="utf-8",
    )
    return target, False


def load_bundle(bundle_dir: Path) -> tuple[dict, list[Segment]]:
    """回读已落盘 bundle：返回 (provenance, segments)。"""
    bundle_dir = Path(bundle_dir)
    bundle_path = bundle_dir / "bundle.md"
    provenance_path = bundle_dir / "provenance.json"
    if not bundle_path.is_file():
        raise AssemblyError(f"bundle 不存在：{bundle_path}")
    import json

    provenance = json.loads(provenance_path.read_text(encoding="utf-8")) if provenance_path.is_file() else {}

    segments: list[Segment] = []
    src: str | None = None
    title: str | None = None
    buf: list[str] = []
    for line in bundle_path.read_text(encoding="utf-8").splitlines(keepends=True):
        match = MARKER_RE.match(line.rstrip("\n"))
        if match:
            if src is not None and title is not None:
                segments.append(Segment(src=src, title=title, text="".join(buf).strip("\n")))
            src, title, buf = match.group(1), match.group(2), []
            continue
        buf.append(line)
    if src is not None and title is not None:
        segments.append(Segment(src=src, title=title, text="".join(buf).strip("\n")))
    return provenance, segments


def diff_bundles(old: list[Segment], new: list[Segment]) -> list[dict[str, str]]:
    """对比两份 bundle 的分段，定位到"哪个源文件哪一节"。

    返回条目：{change, source, section, detail}
    change ∈ 新增小节 / 删除小节 / 正文变化 / 顺序变化
    """
    changes: list[dict[str, str]] = []
    old_map = {(seg.src, seg.title): seg.text for seg in old}
    new_map = {(seg.src, seg.title): seg.text for seg in new}
    old_order = [(seg.src, seg.title) for seg in old]
    new_order = [(seg.src, seg.title) for seg in new]

    for key in new_order:
        if key not in old_map:
            changes.append({"change": "新增小节", "source": key[0], "section": key[1], "detail": "旧 bundle 中不存在"})
        elif new_map[key] != old_map[key]:
            changes.append({"change": "正文变化", "source": key[0], "section": key[1], "detail": "小节内文与旧 bundle 不同"})
    for key in old_order:
        if key not in new_map:
            changes.append({"change": "删除小节", "source": key[0], "section": key[1], "detail": "新 bundle 中已不存在"})

    common_old = [key for key in old_order if key in new_map]
    common_new = [key for key in new_order if key in old_map]
    if common_old != common_new:
        changes.append({"change": "顺序变化", "source": "-", "section": "-", "detail": "共有小节的先后顺序不同"})
    return changes

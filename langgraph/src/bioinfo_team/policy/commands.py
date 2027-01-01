"""shell 命令闸门：白名单 + 全局禁用符 + 路径不得越出项目根。

两档（profile 的 `shell` 字段决定）：
- `readonly` / `allowlist`：只允许只读命令（P1 mock 与只读复核用）；
- `pilot`：在只读命令之外，另允许**执行项目内已存在的脚本**（`bash/sh/sbatch/python3/Rscript <项目内脚本>`），
  但明令禁止自造代码：`python -c`、`Rscript -e`、heredoc（`<<`）、重定向、`cat >`、`tee`、`sed -i`、`rm/mv`。

设计取舍（写进 docs/p1-acceptance.md 的已知局限）：
- 这里只有"命令字符串"这一层检查，挡不住变量间接、旗标换序、相对路径变体；
- 真正的安全边界是三条叠加：执行体拿不到自由拼命令的能力（工具档案受限）+ 写路径 jail
  （写只能走 tools/reports.py，不经过 shell）+ 一切拒绝都留 shell_log。
"""

from __future__ import annotations

import os
import shlex
from dataclasses import dataclass
from pathlib import Path

# 允许的首命令（全部只读）
ALLOWLIST = frozenset({
    "pwd", "ls", "cat", "head", "tail", "wc", "find", "grep", "stat",
    "md5sum", "sha256sum", "du", "file", "sort", "uniq", "cut", "awk", "sed", "cd",
})

# pilot 档额外允许的首命令：只用于"跑项目里已有的脚本 / 看既有作业"，不是自由命令行
PILOT_HEADS = frozenset({"bash", "sh", "sbatch", "squeue", "sacct", "python3", "python", "Rscript", "nproc", "free", "df"})

# 这些首命令必须带一个项目内已存在的脚本路径
SCRIPT_HEADS = frozenset({"bash", "sh", "sbatch", "python3", "Rscript"})

# 任何位置出现即拒绝的字符/串（重定向、串联、命令替换、管道、heredoc）
DENY_TOKENS = (">", ">>", "<", ";", "&&", "||", "|", "$(", "`", "&>", "${", "<<")

# 任何位置出现即拒绝的命令名（写/删/改权限/提权/起进程）
DENY_COMMANDS = frozenset({
    "rm", "rmdir", "mv", "cp", "chmod", "chown", "ln", "dd", "mkfs", "mkswap",
    "sudo", "su", "kill", "pkill", "killall", "shutdown", "reboot", "truncate",
    "tee", "touch", "mkdir", "install", "rsync", "scp", "ssh", "curl", "wget",
    "perl", "ruby", "node", "zsh", "env", "xargs", "eval", "exec", "source",
})

# 会写盘或执行外部程序的 find/sort 旗标
DENY_FLAGS = frozenset({
    "-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0",
    "-fprintf", "-fls", "-o", "--output", "--wrap",
})

# "自造代码"的三个旗标：-c（内联代码）、-e（内联表达式）、-m（模块）
DENY_CODE_FLAGS = frozenset({"-c", "-e", "-m", "--eval", "--expr", "--command"})

# 写文件类的 sed 用法
DENY_SED_FLAGS = frozenset({"-i", "-i.bak", "--in-place"})

PILOT_MODES = frozenset({"pilot"})
READONLY_MODES = frozenset({"readonly", "allowlist", ""})


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str = ""
    rule: str = ""
    cwd: str = ""

    @property
    def exit_code(self) -> int:
        return 0 if self.allowed else -1


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _path_token_ok(
    token: str,
    root: Path,
    *,
    extra_dirs: tuple[Path, ...] = (),
    extra_files: tuple[Path, ...] = (),
) -> bool:
    """形似路径的参数必须落在项目根内（或 pilot 显式批准的只读目录/文件内）。"""
    if token.startswith("-") or token in ("", "."):
        return True
    expanded = os.path.expanduser(token) if token.startswith("~") else token
    if "/" not in expanded and expanded != ".." and not expanded.startswith("~"):
        return True
    if expanded.startswith("~"):
        return False
    candidate = Path(expanded)
    resolved = (candidate if candidate.is_absolute() else root / candidate).resolve()
    if _inside(resolved, root):
        return True
    if any(_inside(resolved, d.resolve()) for d in extra_dirs):
        return True
    return resolved in {f.resolve() for f in extra_files}


def _resolve_script(token: str, root: Path) -> Path | None:
    candidate = Path(token)
    resolved = (candidate if candidate.is_absolute() else root / candidate).resolve()
    if not _inside(resolved, root) or not resolved.is_file():
        return None
    return resolved


def _pilot_script_check(head: str, argv: list[str], root: Path, pilot_cfg) -> Decision:
    """pilot_cfg 存在时的精确脚本放行：Rscript 必须走指定解释器绝对路径 + 参数化快照/批准脚本。"""
    targets = [t for t in argv[1:] if not t.startswith("-")]
    if not targets:
        return Decision(False, f"{head} 必须带一个已批准的脚本路径", "script_missing")
    raw_target = targets[0]
    expanded = os.path.expanduser(raw_target) if raw_target.startswith("~") else raw_target
    cand = Path(expanded)
    target = (cand if cand.is_absolute() else root / cand).resolve()

    extra_scripts = {p.resolve() for p in getattr(pilot_cfg, "extra_scripts", ())}
    snapshot = (root / pilot_cfg.snapshot_rel).resolve()
    rscript = Path(pilot_cfg.rscript).resolve()

    if head == "Rscript":
        exe = Path(argv[0]).expanduser()
        exe_resolved = (exe if exe.is_absolute() else root / exe).resolve()
        if exe_resolved != rscript:
            return Decision(
                False,
                f"Rscript 必须使用指定解释器绝对路径 {rscript}（禁止裸 Rscript 或 base R）",
                "pilot_rscript_path",
            )
        if target != snapshot and target not in extra_scripts:
            return Decision(
                False,
                f"Rscript 只允许运行参数化快照 {snapshot} 或批准的外部脚本，{raw_target!r} 不允许（不能直接跑默认参数源脚本）",
                "pilot_script_not_approved",
            )
        if not target.is_file():
            return Decision(
                False,
                f"脚本 {target} 尚不存在；若运行参数化快照，请先调用 pipeline.snapshot 工具生成",
                "pilot_script_not_found",
            )
        return Decision(True, cwd=str(root))

    if head in ("python3", "python"):
        if target not in extra_scripts:
            return Decision(
                False,
                f"{head} 只允许运行批准的外部脚本 {sorted(str(p) for p in extra_scripts)}，拒绝 {raw_target!r}",
                "pilot_script_not_approved",
            )
        if not target.is_file():
            return Decision(False, f"脚本不存在：{target}", "pilot_script_not_found")
        return Decision(True, cwd=str(root))

    if head in ("sbatch", "bash", "sh"):
        try:
            target.relative_to((root / "workspace" / "shell").resolve())
        except ValueError:
            return Decision(False, f"{head} 脚本必须位于 workspace/shell/ 下：{raw_target!r}", "script_not_in_project")
        if target.suffix != ".sh" or not target.is_file():
            return Decision(False, f"脚本不存在或非 .sh：{raw_target!r}", "script_not_in_project")
        for tok in argv[1:]:
            if tok.startswith(("--output", "--error", "--chdir", "-D")):
                return Decision(False, f"{head} 日志/chdir 参数请写在脚本 #SBATCH 里，并用 job.submit 投递", "pilot_sbatch_flag")
        return Decision(True, cwd=str(root))
    return Decision(True, cwd=str(root))


def check_shell(
    cmd: str,
    project_root: str | Path,
    mode: str = "allowlist",
    pilot_cfg=None,
) -> Decision:
    """判定一条命令能不能跑；只用一次 tokenize，不做猜词。"""
    root = Path(project_root).resolve()
    text = (cmd or "").strip()
    if not text:
        return Decision(False, "空命令", "empty")
    if "\n" in text or "\r" in text:
        return Decision(False, "命令里不许有换行（防止多命令拼接）", "deny_newline")

    for token in DENY_TOKENS:
        if token in text:
            return Decision(False, f"含禁用符号 {token!r}：重定向/串联/管道/命令替换/heredoc 一律拒绝", f"deny_token:{token}")

    try:
        argv = shlex.split(text)
    except ValueError as exc:
        return Decision(False, f"命令无法解析：{exc}", "parse_error")
    if not argv:
        return Decision(False, "空命令", "empty")

    pilot = mode in PILOT_MODES
    head = Path(argv[0]).name
    if head not in ALLOWLIST and not (pilot and head in PILOT_HEADS):
        return Decision(False, f"命令 {head!r} 不在只读白名单内（当前档位 {mode or 'readonly'}）", f"not_allowlisted:{head}")

    for token in argv[1:]:
        name = Path(token).name
        if token in DENY_COMMANDS or name in DENY_COMMANDS:
            return Decision(False, f"参数里出现禁用命令 {token!r}", f"deny_command:{token}")
        if token in DENY_FLAGS:
            return Decision(False, f"旗标 {token} 会写盘或执行外部程序", f"deny_flag:{token}")
        extra_dirs = tuple(getattr(pilot_cfg, "extra_read_dirs", ()) or ()) if (pilot and pilot_cfg) else ()
        extra_files = tuple(getattr(pilot_cfg, "extra_read_files", ()) or ()) if (pilot and pilot_cfg) else ()
        if pilot and pilot_cfg and head in ("sbatch",):
            for flag in ("--wrap", "--output", "--error", "--chdir"):
                if token.startswith(flag):
                    return Decision(False, f"pilot 档 sbatch 不允许参数 {token!r}（请用 job.submit）", "pilot_sbatch_flag")
        if not _path_token_ok(token, root, extra_dirs=extra_dirs, extra_files=extra_files):
            return Decision(False, f"路径 {token!r} 越出项目根 {root} 且不在批准的只读范围内", f"path_outside_project:{token}")

    if head in ("python3", "python", "Rscript") and any(flag in argv[1:] for flag in DENY_CODE_FLAGS):
        return Decision(
            False,
            f"{head} 只允许跑项目里已存在的脚本，禁止 -c/-e/-m 内联代码（执行体不得自造代码）",
            "deny_inline_code",
        )

    if head == "sed":
        if any(flag in argv[1:] for flag in DENY_SED_FLAGS):
            return Decision(False, "sed 不许就地改文件（-i）", "sed_in_place")
        if "-n" not in argv[1:] and not pilot:
            return Decision(False, "sed 只允许 -n（只打印，不改文件）", "sed_requires_n")

    if head == "cd":
        if len(argv) > 2:
            return Decision(False, "cd 只接受一个目标", "cd_arity")
        if len(argv) == 2:
            target = Path(argv[1])
            resolved = (target if target.is_absolute() else root / target).resolve()
            if not _inside(resolved, root):
                return Decision(False, f"cd 目标 {argv[1]!r} 越出项目根", "cd_outside_project")
            return Decision(True, cwd=str(resolved))
        return Decision(True, cwd=str(root))

    if head == "python" and pilot and pilot_cfg is not None:
        pass  # python 归入下方 pilot 脚本校验
    elif head == "python" and head not in PILOT_HEADS:
        return Decision(False, "python 不在当前档位白名单", "not_allowlisted:python")

    if head in SCRIPT_HEADS or (pilot and head == "python"):
        if pilot and pilot_cfg is not None:
            return _pilot_script_check(head, argv, root, pilot_cfg)
        targets = [token for token in argv[1:] if not token.startswith("-")]
        if not targets:
            return Decision(False, f"{head} 必须带一个项目内已存在的脚本路径", "script_missing")
        if _resolve_script(targets[0], root) is None:
            return Decision(
                False,
                f"{head} 只允许执行项目内已存在的脚本，{targets[0]!r} 不存在或越界",
                "script_not_in_project",
            )

    return Decision(True, cwd=str(root))

"""shell 命令闸门：白名单 + 全局禁用符 + 路径不得越出项目根。

设计取舍（写进 docs/p1-acceptance.md 的已知局限）：
- 这里只有"命令字符串"这一层检查，挡不住变量间接、旗标换序、相对路径变体；
- 真正的安全边界是三条叠加：执行体拿不到自由拼命令的能力（工具档案受限）+ 写路径 jail
  （写只能走 tools/reports.py，不经过 shell）+ 一切拒绝都留 shell_log。

返回 Decision 而不是抛异常：节点要把拒绝理由写进 shell_log(exit_code=-1) 并让流程看得见。
"""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from pathlib import Path

# 允许的首命令（全部只读）
ALLOWLIST = frozenset({
    "pwd", "ls", "cat", "head", "tail", "wc", "find", "grep", "stat",
    "md5sum", "sha256sum", "du", "file", "sort", "uniq", "cut", "awk", "sed", "cd",
})

# 任何位置出现即拒绝的字符/串（重定向、串联、命令替换、管道）
DENY_TOKENS = (">", ">>", "<", ";", "&&", "||", "|", "$(", "`", "&>", "${")

# 任何位置出现即拒绝的命令名（写/删/改权限/提权/起进程）
DENY_COMMANDS = frozenset({
    "rm", "rmdir", "mv", "cp", "chmod", "chown", "ln", "dd", "mkfs", "mkswap",
    "sudo", "su", "kill", "pkill", "killall", "shutdown", "reboot", "truncate",
    "tee", "touch", "mkdir", "install", "rsync", "scp", "ssh", "curl", "wget",
    "python", "python3", "perl", "ruby", "node", "bash", "sh", "zsh", "env",
    "xargs", "eval", "exec", "source",
})

# 会写盘或执行外部程序的 find/sort 旗标
DENY_FLAGS = frozenset({
    "-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0",
    "-fprintf", "-fls", "-o", "--output",
})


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


def _path_token_ok(token: str, root: Path) -> bool:
    """形似路径的参数必须落在项目根内（相对路径按项目根解析）。"""
    if token.startswith("-") or token in ("", "."):
        return True
    if "/" not in token and token != ".." and not token.startswith("~"):
        return True
    if token.startswith("~"):
        return False
    candidate = Path(token)
    resolved = (candidate if candidate.is_absolute() else root / candidate).resolve()
    return _inside(resolved, root)


def check_shell(cmd: str, project_root: str | Path) -> Decision:
    """判定一条命令能不能跑；只用一次 tokenize，不做猜词。"""
    root = Path(project_root).resolve()
    text = (cmd or "").strip()
    if not text:
        return Decision(False, "空命令", "empty")
    if "\n" in text or "\r" in text:
        return Decision(False, "命令里不许有换行（防止多命令拼接）", "deny_newline")

    for token in DENY_TOKENS:
        if token in text:
            return Decision(False, f"含禁用符号 {token!r}：重定向/串联/管道/命令替换一律拒绝", f"deny_token:{token}")

    try:
        argv = shlex.split(text)
    except ValueError as exc:
        return Decision(False, f"命令无法解析：{exc}", "parse_error")
    if not argv:
        return Decision(False, "空命令", "empty")

    head = Path(argv[0]).name
    if head not in ALLOWLIST:
        return Decision(False, f"命令 {head!r} 不在只读白名单内", f"not_allowlisted:{head}")

    for token in argv[1:]:
        name = Path(token).name
        if token in DENY_COMMANDS or name in DENY_COMMANDS:
            return Decision(False, f"参数里出现禁用命令 {token!r}", f"deny_command:{token}")
        if token in DENY_FLAGS:
            return Decision(False, f"旗标 {token} 会写盘或执行外部程序", f"deny_flag:{token}")
        if not _path_token_ok(token, root):
            return Decision(False, f"路径 {token!r} 越出项目根 {root}", f"path_outside_project:{token}")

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

    if head == "sed" and "-n" not in argv[1:]:
        return Decision(False, "sed 只允许 -n（只打印，不改文件）", "sed_requires_n")

    return Decision(True, cwd=str(root))

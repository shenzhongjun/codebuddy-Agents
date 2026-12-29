"""测试用假手册仓库（全假名、假数字，不含任何真实手册正文或项目数据）。

为什么用假仓库而不是复制真实 agents/、skills/：
1. 手册唯一真源在仓库里，测试目录出现副本即为违规（P0 红线 1）；
2. 假数据才能断言"裁剪只按标题白名单"，不受真实手册改名影响。
真实仓库的完整性由 test_manifest.py 的集成用例（按环境变量启用）覆盖。
"""

from __future__ import annotations

from pathlib import Path

AGENT_A = """---
name: role-a
description: 假角色 A
tools: Read, Write
---

你是测试用的假角色 A，只做假动作。

## 角色总则
假正文：角色总则，编号 A1。

## 输出格式
假正文：输出格式，编号 A2。
"""

SKILL_A = """---
name: role-a
description: 假角色 A 的手册
---

# 假角色 A 操作手册

> 定位：只为测试装配器。

## 1. 通用步骤
假正文：通用步骤，编号 S1。

## 2. GWAS（仅 GWAS 项目读）
假正文：GWAS 门槛 0.05，编号 S2。

## 3. 甲基化（仅甲基化项目读）
假正文：甲基化 beta 值，编号 S3。

## 5. 坑清单

### 5.1 通用
假正文：通用坑，编号 S51。

### 5.2 GWAS 专用
假正文：GWAS 坑，编号 S52。

### 5.3 甲基化专用
假正文：甲基化坑，编号 S53。

## 6. 代码块示例
```bash
# 这一行长得像标题但不该被切成小节
echo fake
```
"""

AGENT_B = """---
name: role-b
---

你是测试用的假角色 B。

## 只读原则
假正文：只读，编号 B1。
"""

SKILL_B = """---
name: role-b
---

# 假角色 B 手册

## 核对
假正文：核对，编号 B2。

## 9. 成组小节

### 9.1 子一
假正文：子一，编号 B91。

### 9.2 子二
假正文：子二，编号 B92。
"""

PROTOCOL = """---
name: protocol
---

# 假协作协议

## 0. 术语
假正文：术语口径，编号 P0。

## 1. 独立性
假正文：独立性，编号 P1。

### 1.1 消息路由矩阵（硬性）
假正文：路由矩阵，编号 P11。
"""

MANIFEST = """manifest_version = 1
types = ["gwas", "methylation", "somatic", "support"]
protocol_file = "skills/protocol/SKILL.md"

[roles.role-a]
label = "假角色 A"
agent = "agents/role-a.md"
skill = "skills/role-a/SKILL.md"
protocol = true
model_slot = "role-a"
types = ["gwas", "methylation", "somatic", "support"]

[roles.role-a.trim.gwas]
exclude = ["3. 甲基化（仅甲基化项目读）", "5.3 甲基化专用"]

[roles.role-a.trim.methylation]
exclude = ["2. GWAS（仅 GWAS 项目读）", "5.2 GWAS 专用"]

[roles.role-a.trim.somatic]
exclude = [
  "2. GWAS（仅 GWAS 项目读）",
  "3. 甲基化（仅甲基化项目读）",
  "5.2 GWAS 专用",
  "5.3 甲基化专用",
]

[roles.role-a.trim.support]
exclude = [
  "2. GWAS（仅 GWAS 项目读）",
  "3. 甲基化（仅甲基化项目读）",
  "5.2 GWAS 专用",
  "5.3 甲基化专用",
]

[roles.role-b]
label = "假角色 B"
agent = "agents/role-b.md"
skill = "skills/role-b/SKILL.md"
protocol = false
model_slot = "role-b"
types = ["support"]
unavailable_reason = "假角色 B 只做 support"

[roles.role-b.trim.support]
exclude = ["9. 成组小节"]
"""

FILES = {
    "agents/role-a.md": AGENT_A,
    "agents/role-b.md": AGENT_B,
    "skills/role-a/SKILL.md": SKILL_A,
    "skills/role-b/SKILL.md": SKILL_B,
    "skills/protocol/SKILL.md": PROTOCOL,
    "manifest.toml": MANIFEST,
}


def build(root: Path) -> Path:
    """在 root 下铺一套假仓库，返回 manifest 路径。"""
    for rel, text in FILES.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root / "manifest.toml"

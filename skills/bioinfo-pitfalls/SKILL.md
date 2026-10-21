---
name: bioinfo-pitfalls
description: 生信流程陷阱清单（ChinaMAP 网站并发/JWT 陷阱、生成文本 tab 分隔、Rplots.pdf 副产物等）。bioinfo-executor / bioinfo-audit-step / bioinfo-audit-final 开工前必须用 Skill 工具加载本清单；主管派活简报中须提醒对方加载。
---

# 生信流程陷阱清单

> 由 bioinfo-executor / bioinfo-audit-step / bioinfo-audit-final 在开工前加载。其它高频坑（`--covar-number`、fam 性别、样本名规范等）见 `bioinfo-executor` skill 的坑清单，此处不重复。

## 1. ChinaMAP 网站（mbiobank）
- **并发上限**：每账号并发 2 个任务，超限时 Submit **静默失败**（不报错但任务没建）→ 控制并发，提交后复查任务列表确认任务真实存在。
- **JWT**：1 小时过期（`x-gd-jwt` header）；**user_id 与登录名可能不同**（如 shaoshuai→nightdance），用户 home 目录用 jwt payload 里的 `user_id`。

## 2. 生成文本文件
- **一律 tab 分隔**（索引/清单/审核表/交接物），不用空格或全角分隔。

## 3. Rplots.pdf
- 是 R 顶层自动打印产生的**副产物**，不是流程产物 → **发现即删除**，不入交付、不当作图结果核对。

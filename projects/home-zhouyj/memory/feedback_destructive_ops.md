---
name: 批量删除前先 dry-run
description: 高危批量删除/覆盖命令前必须先列出将删内容确认目标，绝不碰项目目录之外路径
type: feedback
---

执行批量删除、批量覆盖类命令（`rm` 通配、`find -delete`、`rsync --delete`、循环删目录等）之前，必须先用只读命令（ls / find -print / dry-run 参数）列出将要影响的文件，确认目标路径和数量符合预期后再执行。绝不修改/删除用户项目目录（如 /mnt/ssd2/work、/mnt/hdd1/work、~/work）之外的路径；系统路径只读。

**Why:** 用户开启了 bypassPermissions + CODEBUDDY_IS_SANDBOX=1 full pass，所有命令无人工关卡直接执行。deny 列表只能挡前缀原样的灾难命令，变量写错（如 $DIR 为空变成 `rm -rf /*`）类事故靠配置挡不住，只能靠执行前的 dry-run 兜底。用户于 2026-10-17 明确要求把此承诺写入记忆。

**How to apply:** 删除范围小（几个明确文件）可直接执行；涉及通配符、变量路径、目录递归、find -delete 时，先打印清单再删。若 dry-run 结果与任务预期不符（数量异常、路径意外），停下来向用户说明，不要继续。

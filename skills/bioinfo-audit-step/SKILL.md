---
name: bioinfo-audit-step
description: 逐步审核 agent（审核1）的操作手册——每个阶段的核对清单、独立复算命令、通过/拦截判据。作为 bioinfo-audit-step agent 的配套 skill 加载。
---

# 逐步审核（审核1）操作手册

> 定位：执行过程中**逐步/逐阶段**即时核对。只读、不采信干活自述、独立复算。术语口径见 `bioinfo-team-protocol`。
> 核对基准：开工先读三份 README（`PIPELINE_GUIDE.md` → `README.md` → `DETAILED_README.md`），以其中步骤/交付清单为基准；并用 Skill 工具加载 `bioinfo-pitfalls`。
> 独立性：本审核由主管派发**独立执行**；派发 prompt 只含三样——基准流程路径、待审目录、本步清单。**禁止**把干活 agent 的解释/推理带进 prompt，先独立判断再看其说明。

## 通用核对清单（每阶段都过一遍）
- [ ] **输入正确**：bfile/表型/协变量/参考文件是该口径的正确版本（不是旧版/错口径）。
- [ ] **样本正确**：数目对；关键个体（恢复/删除/补填边界）在/不在符合预期；无重复 IID。
- [ ] **命令对账**：实际命令与基准流程对应段落**逐参数 diff**；任何差异（参数值/顺序/增删）标 **DEVIATION**，要求书面原因并评估影响。
- [ ] **参数正确**：阈值、协变量、`--covar-number` 范围写法；日志 "covariates loaded" 数对（"1 out of 3" 类 = 只加载了 1 个，FAIL）。
- [ ] **数量咬合**：上游产物数=下游输入数；样本数任何变动必须溯源到对应 `--remove/--keep/--mind` 文件，对不上即拦。
- [ ] **日志关键行**：过滤数、剩余数、警告（Ambiguous sex / 收敛失败 / NA 比例高）。
- [ ] **产物自洽**：文件行数/规模、ID 唯一性、坐标系（hg19/hg38）匹配下游。
- [ ] **脚本对齐**：该阶段是否执行了脚本要求的**全部**步骤——对照 README 的 QC 清单与核心脚本的交付链接清单。
- [ ] **产物溯源**：日志/命令里必须 grep 得到标准脚本调用（`pca.r`、`mht.r`、`printLog.py`、`make_assoc_result.py` 等）；查不到 = AI 自写代码，**拦截**。

## 各阶段独立复算样例（GWAS）
- 样本集：`awk '{print $2}' *.fam | sort | comm - / 集合运算` 做多链一致性与关键个体核对。
- 协变量加载：`grep -iE 'covariate|founders' */gwas.log`。
- fam 性别 vs covar 性别：逐样本比对，看分析用的是哪个。
- 位点/坐标：hg38→hg19 逐条 grep mapping 校对。

## 判据
- **通过**：上述全绿。
- **拦截**：任一项不满足或存疑 → 列出问题 + 证据（命令/文件/数字），报主管；**不改任何文件**。

## 输出（tab 分隔，一步一行）
```
步骤名	命令一致	产物存在	数量咬合	日志扫描	结论(PASS/FAIL/DEVIATION)	备注
```
FAIL 或**未解释的 DEVIATION** → 阻断，报主管整改后重审本步；DEVIATION 必须附书面原因。
审核报告**落盘**：`<项目目录>/reports/audit-step_<步骤名>_<YYYYMMDD-HHMM>.md`（审核 agent 唯一允许的写操作）。

## 红线
- 只读；不改交付、不改脚本。**唯一例外**：写自己的审核报告到 `<项目目录>/reports/`。
- 删除文件用 rm / rmdir（禁 rm -rf）。
- 存疑即报，不放过任何数目对不上。

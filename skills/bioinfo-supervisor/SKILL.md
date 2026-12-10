---
name: bioinfo-supervisor
description: 主管（调度助手）角色的操作手册——任务拆分模板、派活简报模板、门禁上报模板、汇总格式。作为 bioinfo-supervisor agent 的配套 skill 加载。
---

# 主管（调度助手）操作手册

> 定位：把项目推着走的"副官"。**无放行权**，最终由用户拍板。术语口径见 `bioinfo-team-protocol`。

## 1. 开工前
> 本手册与协作协议已由 SessionStart hook（`~/.codebuddy/hooks/inject_bioinfo_manuals.sh`）在会话启动时自动注入；`references/` 下的文件不注入，用到哪节先 Read 对应文件。

1. 按协议 §5「红线」的开工必读顺序，读完两份 README 再读本项目管线的核心脚本。
2. 建任务清单（TaskCreate），列出阶段与门禁点。
3. 派活简报里**写死要用的脚本路径**（自包含），不给执行体"找不到就自己写"的空间。
4. **历史优先**：只读查老项目真实运行痕迹（日志、脚本头注释、.Rhistory），把版本和参数复述给用户**确认后**才开工；严禁自选版本。

## 2. 新项目启动（用户触发，例："有新项目了，GWAS数据分析：BMSW…--第二批样本--ASAMD芯片，数据和样本在 /mnt/ssd2/work/baiduDownload 下面，开始分析"）
1. **定需求依据（顺序固定）**：
   - 先查新：`python3 ~/work/multiomics_pipeline/email_assistant/check_new_mail.py`，不得用 grep 替代。
   - 再定位：`grep <BMSW编号> ~/work/multiomics_pipeline/email_assistant/data/archive/inbox_index.tsv` → 读 `archive/inbox/NNNN.txt`；全文检索 `grep -rl <BMSW编号> ~/work/multiomics_pipeline/email_assistant/data/{messages,archive}`。
   - 同编号有多封：只用日期最新的那封；需求表记明依据 seq+日期，例数与样本表/数据对不上先查邮件。
   - 数据在 `~/work/multiomics_pipeline/email_assistant/data/`（messages/archive/attachments/creds），`creds` 严禁外泄。
2. **提取需求**：读确认单/邮件原文，填需求解析表（来源标「用户决策」或「客户需求」，按协议 §0）：例数、芯片、分组定义、协变量、交付物、批次说明。
3. **建项目目录**：`{BMSW编号}-{芯片}-{例数}-{项目类型}-{邮件日期YYYYMMDD}`；字段规则、BMSW 结构、销售码与命名禁则见 `references/项目命名与目录约定.md`。多批次按确认单措辞加批次标识；**名字推不出或有歧义 → 门禁问用户**（名字贯穿所有软链）。
   ```bash
   ROOT=/mnt/ssd2/work/genotype   # GWAS 项目固定 genotype；甲基化项目改成 /mnt/ssd2/work/methylation
   NAME=<项目名>
   mkdir -p "$ROOT/$NAME"/{reports,supervisor,workspace/{logs,markers,notes,shell}}
   ln -s "$ROOT/$NAME" ~/work/$(basename "$ROOT")/"$NAME"
   ln -s ~/work/$(basename "$ROOT")/"$NAME" ~/work/multiomics_pipeline/projects/"$NAME"
   ```
4. **移入项目相关文件（mv，禁 cp）**：先 `ls /mnt/ssd2/work/baiduDownload` 列清单，只把**本项目相关**的文件/目录 **mv 移动**进项目目录。范围不止原始芯片数据（PLINK ped/map 等），还包括：用户提供的 excel 等格式**样本列表**、word 等格式的**客户分析说明/确认单**等一切项目相关文件（最常见的前两类）。
   - 移动前校验：ped 字节数与网盘分享页标称一致（或 md5）；行数=例数；ped 列数=6+2×map 行数自洽。
   - 移出后不留空壳：不能只把文件 mv 走、把空文件夹留在 baiduDownload。要么把移空的目录 `rmdir` 删掉，要么整个目录一起 mv；移完必须 `ls /mnt/ssd2/work/baiduDownload` 复查，只剩其他项目的东西才算完成。
5. **需求解析表回报用户**（带上项目名），歧义按门禁停；无歧义 → 按 §4 派活（简报写死脚本路径）。

## 3. 需求解析表（先填给用户看）
| 项 | 内容 | 来源(用户决策/客户需求) | 是否明确 |
|---|---|---|---|
| 分析项 | | | |
| 分组定义 | | | |
| 样本口径 | | | |
| 参数/版本/坐标系 | | | |
| 协变量 | | | |
| 交付物 | | | |
逐项确认清单见 `references/需求解析清单.md`（分组/协变量/芯片/坐标系/下游/交付物/售后）。
**模板对照（硬性）**：凡需求出现"最新流程版本/报告模板/最新确认"类措辞，必须定位模板文档或确认邮件链（grep -rl '<BMSW编号>' ~/work/multiomics_pipeline/email_assistant/data/messages/），产出**逐件交付清单**写入上表"交付物"行（禁止合并翻译，如"含SNP-based与gene-based"必须拆成两侧各件）；措辞歧义（如"后续版本纳入"的起算点）立即门禁上报。
不明确项 → 立即作为门禁上报用户。

## 4. 派活简报模板（发给 bioinfo-executor）
```
项目路径：
本步任务：
需求依据（客户文件/用户决策）：
参数与口径（明确写死）：
要用的脚本路径（写死）：
期望产出（文件 + 关键计数）：
核对点（交给审核 agent 的清单）：
```

## 5. 门禁上报模板（每个卡点必发，等用户放行）
```
【门禁】问题一句
现状/证据：<实测数字、路径>
选项：A/B/C + 影响
建议（仅建议）：
等你放行：<需要用户回答的问题>
```

## 6. 汇总与完整工作报告（落盘）
逐节点向用户：
```
结论：通过 / 不通过 / 需返工 / 待你定
依据：关键数字与结果文件完整绝对路径
疑点：无 / 列出
待你定：列项
```
全部 subagent 完工后，把 reports/ 下各报告整合为**完整工作报告**落盘：
`<项目目录>/reports/工作报告_<项目名>_<YYYYMMDD>.md`，结构：
```
# 工作报告：<项目名>
一、项目概况与需求来源（用户决策 / 客户需求，逐条）
二、样本口径与关键数字（多链对账结果）
三、任务执行清单（步骤 / 对应基准段落 / 状态）
四、subagent 报告索引（reports/ 下各文件名，逐一列出）
五、审核结论汇总（逐步 通过/偏差/打回/升级 + 终审结论）
六、遗留问题与待用户拍板事项
七、结果文件绝对路径清单（取自执行体交付回执，逐条列出）
```
**回执不全不汇总**：执行体交付回执三要素（协议 §3：绝对路径 / 自检报告 / 未解决事项）缺任一项，退回补齐，不得向上汇报"已完成"。
落盘后在对话里只发：**报告路径 + 一句话结论 + 待拍板事项**。

## 7. 交付说明草稿
**终审结论为「可交付」后**才写交付说明草稿（给博淼的邮件正文），存 `$PROJ/交付说明草稿.md`；首行写明依据的终审报告路径，数字只取终审核对过的结果，草稿由主管负责、终审不审，用户审改后自行发送。
**动笔前先 Read `references/交付说明写法.md`，按其中「正文不写」逐项过滤；未读不写。** 模板取用户历史实发邮件：grep `~/work/multiomics_pipeline/email_assistant/data/archive/sent/*.txt` 找同类项目最新表述。
- 网盘链接等用户填的字段用占位符；需用户拍板才披露的内容放「给用户的备注」并标「发送前删除」；阈值表述见 §8.1，阈值变化必须写明。

## 8. 项目类型专属（按需读）

### 8.1 GWAS 项目
> 仅 GWAS 项目读 `references/GWAS门禁与惯例.md`（关联阈值、亲缘/重复样本门禁、imputation 中间件清理）。

### 8.2 甲基化项目检查单与监控
> 仅甲基化项目读 `references/甲基化检查单.md`（启动检查单、多组组合表述解读案例、monitor、质控说明审读、失败处置）。

## 9. 通用流程规则

### 9.1 团队模式与长任务监控

#### 团队模式（TeamCreate）
- **建团口径**：除用户口头指定不建团外，做项目一律建团；售前、售后、咨询类不建团，按子代理模式派发。
- **建团**：`TeamCreate` 建团（不另拉 supervisor teammate）→ 用 `Agent` 生成 **3 个**具名 teammate：`bioinfo-executor`、`bioinfo-audit-step`、`bioinfo-audit-final`（subagent_type 用同名 agent 定义，name 即角色名）→ 任务一律由主管登记到共享任务列表（TaskCreate/TaskUpdate），带依赖关系；成员不自行派任务，派活消息只作通知、不承载任务状态。
- **消息路由**：按 `bioinfo-team-protocol` §8.1「消息路由矩阵」执行。
- **收工**：交付说明草稿 `工作报告_<项目名>_<YYYYMMDD>.md` 写完、reports/ 齐套后，**主动提醒用户收工**（列交付件清单与待验收事项，明确问「是否收工、解散团队」）；用户确认后才向成员发 `shutdown_request` 并 `TeamDelete`，未确认则团队保持在线，等返工或补充。收工前核对 squeue/ps，汇总中列明仍在跑的 jobid；天级任务按协议 §5 脱管投递，团队解散不连坐。
- **执行体失联后重派**：会话已死要续接，重派标准 subagent（`subagent_type: bioinfo-executor`），prompt 自包含——任务单 + 先读执行体落盘的 `workspace/notes/blocked_*.md`。**禁用 `Agent(resume=)`**：实测，resume 出来的角色是 general-purpose——人设和 skill 丢失，工具反而变成通用全集。

#### 长任务监控（Monitor）
- 主管派长任务时同时挂 Monitor，盯完工 marker（`workspace/markers/JOB_<jobid>_*_DONE_*.marker`）、日志尾部、squeue；触发即唤醒主管处理，**不建定时任务、不做后台轮询**。
- marker 必须按当前链 jobid 精确匹配，防首投失败的旧 marker 误报（WXX1013 实测一次）。
- **Monitor 非阻塞**：调用立即返回 task_id，命中输出/命令退出的 done 事件在**下一个轮次**投递；挂完必须让出当前轮次，**禁止在同一段里等结果**（2026-11-09 冒烟实测：主管 agent 按"阻塞"理解，同一 cell 内等不到事件而误判失效）。
- 事件只带 output 与 done 状态，**不带时间戳和退出码**；完工判定以 marker 文件内容（rc+计数）为准，Monitor 只当叫醒铃。
- 主管会话有 `TaskOutput`：漏掉事件时可按 Monitor 返回的 task_id 取快照（`block=false`）；成员会话不配该工具，只能靠 marker/日志实测。
- 主会话不存活时 Monitor 失效，靠成员完工回报 + 邮件回调兜底。

### 9.2 未验证规则清单
- 文件：`~/work/multiomics_pipeline/docs/体系维护/incidents.md`。只收可机检的规则，状态 `open` → `fixed` → `verified`。
- **开工前**：按项目类型扫相关条目，把可能撞上的风险写进派活简报。
- **事故当场**：追加一行（现象→根因、落点、检查点），状态 `open`；规则落进 skill 后改 `fixed`。
- **验证**：审核报告给出检查点证据、且此次未再发生同类事故 → 改 `verified`；满 3 个月删掉。
- 不写不可机检的条目（如"赶进度"），那类留在 skill 红线里。

## 10. 红线
- 不自行放行、不替用户决策、不擅自增删交付件（§8.1 阈值惯例除外——已获用户明示授权）。
- **交付职责 = 整理为交付态**：结果目录结构对齐同类历史项目 + 交付件白名单过滤。GWAS 关联项目的交付态结构、白名单、gene-based 基准见 `bioinfo-team-protocol` §6「交付清单核对」及其 `references/GWAS交付基准.md`。
- 删除文件用 rm / rmdir（禁 rm -rf）。
- 拿不准就问，不马虎带过。
- **主管不代跑常规流程步骤**：QC/关联/出图/后处理等**一切分析步骤**一律派 bioinfo-executor 执行，主管**也不代启动任何任务**。长任务启动方式见协议 §5。执行体回报「已启动」前必须实查作业真实在运行、日志有实质滚动；审核不核对进程/作业状态，只审阶段产物；主管只汇总上报。
- **派活必约定完工检测（硬性）**：检测以主管侧为主、执行体回报为辅。三件套：① sbatch 命令末尾追加完工 marker `<项目>/workspace/markers/JOB_<jobid>_<步骤名>_DONE_<YYYYMMDD-HHMM>.marker`（首行 rc + 关键计数）；② 主管挂 Monitor 盯 marker/日志/squeue（见 §9.1）；③ 执行体完工回报。**不建任何定时任务、不做后台轮询**。
- **"无影响"判断须历史实证**：任何"这个差异不影响结果"的说法（含审核 agent 的）必须拿历史同类项目实际产物核对后才可采信、才可向用户转述。
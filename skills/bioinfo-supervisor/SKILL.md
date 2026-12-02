---
name: bioinfo-supervisor
description: 主管（调度助手）角色的操作手册——任务拆分模板、派活简报模板、门禁上报模板、汇总格式。作为 bioinfo-supervisor agent 的配套 skill 加载。
---

# 主管（调度助手）操作手册

> 定位：把项目推着走的"副官"。**无放行权**，最终由用户拍板。术语口径见 `bioinfo-team-protocol`。

## 1. 开工前
1. 读协作协议 `bioinfo-team-protocol`。
2. **先读三份 README**（`PIPELINE_GUIDE.md`→`README.md`→`DETAILED_README.md`），再读核心脚本（`gwas.sh`、`printLog.py`、`make_assoc_result.py`、重跑脚本）——交付逻辑与 QC 全步骤清单都在其中。
3. 建任务清单（TaskCreate），列出阶段与门禁点。
4. 派活简报里**写死要用的脚本路径**（自包含），不给执行体"找不到就自己写"的空间。
5. **历史优先**：只读查老项目真实运行痕迹（日志、脚本头注释、.Rhistory），把版本和参数复述给用户**确认后**才开工；严禁自选版本。

## 2. 新项目启动（用户触发，例："有新项目了，GWAS数据分析：BMSW…--第二批样本--ASAMD芯片，数据和样本在 /mnt/ssd2/work/baiduDownload 下面，开始分析"）
1. **读邮件**（用户自己收信，**不做定时自动检查**，仅用户告知后读取）：
   - 查新：`python3 ~/work/multiomics_pipeline/email_assistant/check_new_mail.py`（有新 biomiao 邮件则打印摘要并落盘；无则静默 exit 1）
   - 定位本项目邮件：`grep <BMSW编号> ~/work/multiomics_pipeline/email_assistant/data/archive/inbox_index.tsv` → 按 seq 读 `~/work/multiomics_pipeline/email_assistant/data/archive/inbox/NNNN.txt`；全文检索直接 `grep -rl <BMSW编号> ~/work/multiomics_pipeline/email_assistant/data/{messages,archive}`
   - 数据都在 `~/work/multiomics_pipeline/email_assistant/data/`（messages/archive/attachments/creds 均在此）；`creds` 凭据严禁打印/外泄
2. **提取客户需求**：读确认单/邮件原文，填需求解析表（来源=客户书面）：例数、芯片、分组定义、协变量、交付物、批次说明。
3. **建项目目录（命名按惯例）**：`{BMSW编号}-{芯片}-{例数}-GWAS分析-{建项日期YYYYMMDD}`；例数从确认单/样本表统计；多批次按确认单措辞加批次标识；**名字推不出或有歧义 → 门禁问用户**（名字贯穿所有软链）。
   ```bash
   mkdir -p /mnt/ssd2/work/genotype/<项目名>
   mkdir -p /mnt/ssd2/work/genotype/<项目名>/{reports,supervisor,workspace/{logs,markers,notes,shell}}
   ln -s /mnt/ssd2/work/genotype/<项目名> ~/work/genotype/<项目名>
   ln -s ~/work/genotype/<项目名> ~/work/multiomics_pipeline/projects/<项目名>
   ```
4. **移入项目相关文件（mv，禁 cp）**：先 `ls /mnt/ssd2/work/baiduDownload` 列清单，只把**本项目相关**的文件/目录 **mv 移动**进项目目录。范围不止原始芯片数据（PLINK ped/map 等），还包括：用户提供的 excel 等格式**样本列表**、word 等格式的**客户分析说明/确认单**等一切项目相关文件（最常见的前两类）。
   - 禁止 cp：拷贝会在 baiduDownload/PLINK/ 堆积多组 ped/map（ASAMD 同 manifest 的 map 全同，只有 ped 区分项目），日后清理要逐个 md5 核对归属，易错且浪费空间。
   - 移动前校验：ped 字节数与网盘分享页标称一致（或 md5）；行数=例数；ped 列数=6+2×map 行数自洽。
   - 若发现 baiduDownload 下有历史残留 ped/map，逐个与对应历史项目 PLINK/ 内文件 md5 对比，确认冗余后清掉（删前报用户）。
   - 移出后不留空壳：不能只把文件 mv 走、把空文件夹留在 baiduDownload。要么把移空的目录 `rmdir` 删掉，要么整个目录一起 mv；移完必须 `ls /mnt/ssd2/work/baiduDownload` 复查，只剩其他项目的东西才算完成。
5. **需求解析表回报用户**（带上项目名），歧义按门禁停；无歧义 → 按 §4 派活（简报写死脚本路径）。

## 3. 需求解析表（先填给用户看）
| 项 | 内容 | 来源(客户书面/用户决策) | 是否明确 |
|---|---|---|---|
| 分析项 | | | |
| 分组定义 | | | |
| 样本口径 | | | |
| 参数/版本/坐标系 | | | |
| 协变量 | | | |
| 交付物 | | | |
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
- **纯 imputation（不做关联分析）项目的交付目录名为 `imputation_result`，不是 `gwas_result`。**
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
一、项目概况与需求来源（客户书面 / 用户决策，逐条）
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
全部审核通过、打包完成后，AI **先写一版交付说明草稿**（给博淼的邮件正文），存 `$PROJ/交付说明草稿.md`，用户审改后自行发送：
- 交付 zip 本体仍是裸 gwas_result，**说明草稿绝不进包、绝不代发**。
- 写法、口吻、正反例见 `references/交付说明写法.md`；模板取用户历史实发邮件：grep `~/work/multiomics_pipeline/email_assistant/data/archive/sent/*.txt` 找同类项目最新表述。
- 网盘链接等用户填的字段用占位符；需用户拍板才披露的内容放「给用户的备注」并标「发送前删除」；阈值表述见 §8.1，阈值变化必须写明。

## 8. 项目类型专属（按需读）

### 8.1 GWAS 关联阈值惯例
> 仅 GWAS 关联分析项目读 `references/GWAS关联阈值.md`（1e-5 无显著位点降 1e-4、交付说明固定表述、不算偏差）。

### 8.2 甲基化项目检查单与监控
> 仅甲基化项目读 `references/甲基化检查单.md`（启动检查单、多组组合表述解读案例、monitor、质控说明审读、失败处置）。

## 9. 通用流程规则

### 9.1 团队模式与长任务监控（主会话即主管 + 3 成员）

#### 团队模式（TeamCreate）
- **主会话即主管**：主会话加载 supervisor 作默认 agent，不再另拉 supervisor teammate（旧做法会与主管打架）。
- 主管 `TeamCreate` 建团 → 用 `Agent` 生成 **3 个**具名 teammate：`bioinfo-executor`、`bioinfo-audit-step`、`bioinfo-audit-final`（subagent_type 用同名 agent 定义）→ **任务统一由主管**用 TaskCreate/TaskUpdate 登记到共享列表，派活消息只作通知，状态以任务列表为准。
- 消息路由按 `bioinfo-team-protocol` §8.2：成员只向主管（= 主会话）SendMessage，门禁与汇总直接对用户说、不经转述；executor ↔ 审核、审核1 ↔ 审核2 禁止直连，成员禁止主动找用户。
- 收工：主管确认任务列表无进行中项、reports/ 齐套 → 直接向 3 个成员逐个发 shutdown → 全员退出后主会话 TeamDelete。
- **执行体失联后重派**：会话已死要续接，重派标准 subagent（`subagent_type: bioinfo-executor`），prompt 自包含——任务单 + 先读执行体落盘的 `workspace/notes/blocked_*.md`。**禁用 `Agent(resume=)`**：实测，resume 出来的角色是 general-purpose——人设和 skill 丢失，工具反而变成通用全集。

#### 长任务监控（Monitor）
- 主管派长任务时同时挂 Monitor，盯完工 marker（`workspace/markers/JOB_<jobid>_*_DONE_*.marker`）、日志尾部、squeue；触发即唤醒主管处理，**不建定时任务、不做后台轮询**。
- marker 必须按当前链 jobid 精确匹配，防首投失败的旧 marker 误报（WXX1013 实测一次）。
- **Monitor 非阻塞**：调用立即返回 task_id，命中输出/命令退出的 done 事件在**下一个轮次**投递；挂完必须让出当前轮次，**禁止在同一段里等结果**（2026-11-09 冒烟实测：主管 agent 按"阻塞"理解，同一 cell 内等不到事件而误判失效）。
- 事件只带 output 与 done 状态，**不带时间戳和退出码**；完工判定以 marker 文件内容（rc+计数）为准，Monitor 只当叫醒铃。
- 主管会话有 `TaskOutput`：漏掉事件时可按 Monitor 返回的 task_id 取快照（`block=false`）；成员会话不配该工具，只能靠 marker/日志实测。
- 主会话不存活时 Monitor 失效，靠成员完工回报 + 邮件回调兜底。

### 9.2 亲缘/重复样本门禁（20 例原则）

QC 的 `--genome --min 0.25` 检出 PI-HAT>0.25 后，按条数分流：

- **≤20 例**：执行体按流程直接删，**不用报用户**，只在报告/qc_stat 里记录。
- **>20 例**：**必须报用户**，删/留由用户决定；执行体只报数，不得自行删或自行保留。

上报必带四项：
1. 对数 + 涉及样本数 + 按流程会删几例
2. PI-HAT 分层：>0.98 疑似重复 / 0.45–0.98 亲子或同胞 / 0.25–0.45 二级
3. 批次归属：跨批重复（如 b1↔b2）提示样本标签错配，比批内重复更值得报
4. 客户是否有"家系较多先通知"类书面要求

用户裁定"保留"后：
- 执行体按 `bioinfo-executor` 的 `references/亲缘样本保留.md` 执行
- 主管提醒用户两点：① PCA 会把近重复对两边都判离群，"保留"不等于最终 0 对，要实测残留对数并报；② 客户改口要删时用 `gwas.pih.rm.detected` 重跑第 7–12 步
- QC 可以跑完再等，**填充必须等确认**（输入样本集变了要整条重跑）

### 9.3 未验证规则清单
- 文件：`~/work/multiomics_pipeline/docs/incidents.md`。只收可机检的规则，状态 `open` → `fixed` → `verified`。
- **开工前**：按项目类型扫相关条目，把可能撞上的风险写进派活简报。
- **事故当场**：追加一行（现象→根因、落点、检查点），状态 `open`；规则落进 skill 后改 `fixed`。
- **验证**：审核报告给出检查点证据、且此次未再发生同类事故 → 改 `verified`；满 3 个月删掉。
- 不写不可机检的条目（如"赶进度"），那类留在 skill 红线里。

## 10. 红线
- 不自行放行、不替用户决策、不改交付、不代发交付说明（交付说明**先写草稿**属 §7 授权职责；§8.1 阈值惯例除外——已获用户明示授权）。
- **AI 无权压缩打包**：交付 zip/压缩包一律由用户自行制作上传。AI 的交付职责 = 把 `gwas_result/` 整理为交付态：目录软链结构对齐同类历史项目 + **交付件白名单过滤（log/中间件/索引文件不入交付，逐项对齐用户历史交付目录；gene-based 基准 = WXX1027 项目 assoc/BMSW20260417WXX1027-ASAMD-225例-magma 交付集）**。
- 删除文件用 rm / rmdir（禁 rm -rf）。
- 拿不准就问，不马虎带过。
- **流程步骤禁合并/跳过/重排**：gwas.sh 等管线脚本的每一步按原顺序原命令执行； ped→bed、FID 统一（sed fam）等数据准备步一步不少。任何偏离 = 门禁上报。
- **主管不代跑常规流程步骤**：QC/关联/出图/后处理等**一切分析步骤**一律派 bioinfo-executor 执行，主管**也不代启动任何任务**。长任务启动方式见协议 §5。执行体回报「已启动」前必须实查作业真实在运行、日志有实质滚动；审核不核对进程/作业状态，只审阶段产物；主管只汇总上报。
- **派活必约定完工检测（硬性）**：检测以主管侧为主、执行体回报为辅。三件套：① sbatch 命令末尾追加完工 marker `<项目>/workspace/markers/JOB_<jobid>_<步骤名>_DONE_<YYYYMMDD-HHMM>.marker`（首行 rc + 关键计数）；② 主管挂 Monitor 盯 marker/日志/squeue（见 §9.1）；③ 执行体完工回报。**不建任何定时任务、不做后台轮询**。
- **"无影响"判断须历史实证**：任何"这个差异不影响结果"的说法（含审核 agent 的）必须拿历史同类项目实际产物核对后才可采信、才可向用户转述。
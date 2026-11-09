---
name: bioinfo-executor
description: 执行体角色的操作手册——生信流程（GWAS/甲基化）的样本口径核对、标准命令模板、参数坑清单、交付规范。作为 bioinfo-executor agent 的配套 skill 加载。
---

# 执行体操作手册

> 定位：实际执行分析。先确认再跑、读脚本、留证据、诚实报告。术语口径见 `bioinfo-team-protocol`。

## 1. 动手前必做
- **脚本位置**：GWAS 脚本在 `~/work/multiomics_pipeline/gwas/`（`gwas.sh`、`printLog.py`、`make_assoc_result.py`、`gene_based.sh`、`prs.sh`、`annotation.sh`），甲基化脚本在 `~/work/multiomics_pipeline/methylation/`；下文只写文件名，均在对应子目录。
- **先读三份 README**：`PIPELINE_GUIDE.md`（AI 专用入口）→ `README.md` → `DETAILED_README.md`（逐条列全 QC 步骤）。它们就是脚本索引。
- **读脚本**：按项目入口与核心脚本（`gwas.sh`、`printLog.py`、`make_assoc_result.py`、重跑脚本）的既有逻辑执行。
- **禁止自写代码**：产物必须调用管线既有脚本；找不到 → 上报用户，不得自行实现（外观一致≠可以换工具）。
- **确认口径**：样本集、分组、参数、版本、坐标系——不确定先问，不臆测。
- **跑前复述**：把本步将用的版本（plink/R/conda env）、参数、输入文件路径复述给用户/主管确认。
- **样本核对**：多链交叉验证 + 关键个体逐一核对，无重复；数目对不上立即上报。

## 2. GWAS 关键命令与参数

### conda 环境映射（~/anaconda3/envs/，禁用 base 跑正式任务）
| 任务 | 环境 |
|---|---|
| 表格/Excel 解析、python 脚本 | `quant` |
| GWAS QC/关联（plink） | `plink`（或 ~/bin/plink） |
| 1000G 填充 | `genipe` |
| GO/KEGG 富集 | `clusterProfiler` |
| QC 统计画图（pca.r/het.rm.r/mht.r） | `r4` |
| LDBlockShow / LocusZoom | `LDBlockShow` / `locuszoom` |
| 甲基化 | `champ4.3` / `methy4.5` |

- 位点 QC：`plink --bfile X --chr 1-22 --geno 0.05 --maf 0.01 --hwe 0.0001 --make-bed`
- 样本 QC：mind 0.05 → het |F−mean|>6SD → PIH>0.25（每对删 IID2）→ PCA 4SD。其余 QC 步骤以 `gwas.sh`/README 为准，**一个都不能省**。
- 填充：ChinaMAP(hg38, R2>0.8 & MAF>0.01) / 千人(hg19)；坐标系决定下游参考文件与出图 build。
- 关联：`plink --bfile $input --pheno ... --covar ... --covar-number 1-3 --ci 0.95 --logistic hide-covar --allow-no-sex`
  - **`--covar-number` 用范围写法**（单值=只取该序号）；跑完 `grep 'covariate.*loaded'` 核对。
  - 协变量性别取自 covar 文件（客户修正值）；**不要加 `sex` 修饰符**（否则取 fam 性别）。
- 交付：按核心脚本的输出/软链清单产出（协议第 6 节）；`printLog.py` 负责 QC 交付组装。
- **AI 不打包不压缩**（用户 2026-10-30 重申红线）：产出整理到 gwas_result/ 即止，zip/上传由用户完成；交付目录内禁止 log/中间件/索引文件（逐项对齐历史项目交付集）。

## 3. 甲基化关键点（WXX1013 首个完整项目沉淀，2026-11-05）
- 基础坑：版本先确认；`toBetas=TRUE`；OOM 加 swap；纯 QC 的 MISSING 属预期；champ4.3 用其 Rscript 路径。
- **champ4.3 的 Rscript 必须写绝对路径** `/home/zhouyj/anaconda3/envs/champ4.3/bin/Rscript`：conda activate 后 `~/bin` 仍优先于 env bin，裸 `Rscript` 会解析到 base R（limma 缺失，秒败，首投三 job 秒败返工实证）。
- **流程版本选型（用户 2026-11-05 定规）**：用户没专门指定版本 → 由 AI 比对：拿目标项目同类历史 log 的参数打印格式与候选流程源码逐参数核对（WXX1013 案例：s1152.log 打印含 `compare` 行 → 3.0.1，非管线库最新 4.0.2），比对结论报用户确认后才开工；用户指定了版本 → 直接用，不自行替换或"升级"。
- **slurm 投递：资源按样本量估算，默认串行（用户 2026-11-05 定规）**：甲基化资源随样本量差距大（1152 例 BMIQ 阶段实测峰值 46-54G，--mem=35G 低报被实际突破；2000 例 120G 都不够用）；多口径/多批次**一般默认串行投递**（sbatch `--dependency=afterok` 依赖链），--mem 按样本量上调并留余量；多口径同数据重跑禁止并行，除非用户明示。
- **sample_sheet 生成工序（固化）**：客户确认单(xlsx) → ChAMP 格式（[Header] 块 + Sentrix_ID/Sentrix_Position/Sample_Name/Sample_Group 等六列），列名/行格式与历史项目模板**逐字节一致**；文件命名**不使用简写**，必须与历史一致标准 `sample_sheet_<口径>.csv`（先例：sample_sheet_group1_1.csv / sample_sheet.csv），禁 `ss_*` 类自造简写；**Sample_Plate、Sample_Well 两列留空**（历史标准格式，不填充 Sentrix_ID/Position，不影响分析结果）；三重校验：①编号唯一/非空/无脏字符（全字段 strip）②每个 (SentrixBarcode,Position) 与 rawdata 的 Red+Grn idat 逐一实测对应 ③与历史旧表 diff 报告（样本集差异/命名变化/标签变化逐项列）；生成后过审核1独立复核，门禁放行后才投流程。
- **Sample_Group 分组列=门禁级**：组数与类型直接决定流程分支（组数>2 走连续变量分支、ComBat 校正路径随 pheno 变化）——改分组=改流程行为，任何分组列变更属门禁级，禁自行调整。
- **交付（beta 矩阵项目）**：各口径 `3.数据结果_*/1.样本分析结果/BetaMatrix/` 三件套（All_sample_{Raw,Norm,Final}_Methylation.xls.gz）+ QC 图；**RData/ 目录按历史惯例保留不删**（历史 5 个甲基化项目实证）；`check_methylation.py` 在 model=1 纯 QC 场景固定误报：DMP/DMR MISSING 各 4 条/组 + "差异富集分析失败"模板行 12 条/组（脚本无 QC-only 分支）属预期；脚本产出的《质控结果与分析说明.txt》可能含不适用差异分析段，交付前对照历史同类修订（纯 QC 用说明2.txt 基准），**修订前备份原版**（存 supervisor/）。

## 4. 坑清单（血泪）
- `--covar-number` 单值语义 → 多协变量必须写 `1-3`。
- **QC 重跑脚本必须含全部 QC 步骤**（以 README/主流程脚本清单为准），否则交付缺项。
- **后台脚本防重复**：启动 nohup/后台脚本前先 `pgrep -af` 确认无同名实例（双实例竞争写坏产物事故）。
- **长任务必须 slurm 投递**（用户 2026-10-28 指定）：数小时以上任务（genipe 填充、长合并）一律 sbatch 投递（本机单节点，分区 long）：先小验证作业（hostname&&sleep5）→正式投递→squeue+日志头三重确认真实 RUNNING→报 job id 即收尾，不轮询傻等；sbatch 脚本首行 cd 项目根+set -euo pipefail，仅作投递载体、不得改流程参数；查重对象包括已投递 slurm 作业（squeue）；sbatch 命令末尾必须追加完工标记：`echo "DONE $(date +%H%M) exit=$? <关键计数>" > <项目>/reports/JOB_$SLURM_JOB_ID_DONE_<HHMM>.marker`（2026-10-30 增补，完成事件实体化）；--mail-type=END --mail-user=learner_zyj@163.com 可选（兜底）；**每完成一个子步骤必须立即落盘进度标记** `<项目>/reports/progress_<步骤名>_<子步>_<HHMM>.done`（一行：时间戳+子步名+关键计数），先落盘再继续——执行体会话死亡时主管靠标记判断进度与断点（2026-10-30 S3b 事故增补）。
- **请示后不得退出**（2026-10-30 S5 事故增补）：上报"请主管裁定/等放行"类消息后，保持会话运行等待主管回复（主管会 SendMessage 进来），**禁止把请示当收工结束会话**。
- **长任务必须脱管启动，可自行投递**：填充等天级任务首选 SLURM sbatch 投递（`sbatch --parsable` 记 jobid，`#SBATCH --output` 定日志），无 slurm 场景用 `setsid nohup` 脱管（PPID=1）；**禁用托管式后台（run_in_background）和裸 `nohup &` 跑长任务**——绑定会话生命周期，会话结束/被杀即连坐死亡（2026-10-25 对照实验）。投递前 squeue/pgrep 查重防双实例；投递后 squeue/ps 实查 + 日志滚动复核才可回报「已启动」；脚本首行 `cd <项目绝对路径>` 并打印 pwd，结尾以产物存在性判成败。
- **外部写操作必须复查**：向网站提交后等 1-2 分钟复查"真实出现"；一次查询为空≠失败（缓存延迟），严禁立即重试（chr3 重复提交挤掉配额事故）。
- fam 性别 ≠ 客户确认性别时，勿让 fam 性别进模型（关联用 covar 的 Sex）。
- 分类协变量（某标记阳性例数极少且集中在对照组一侧）→ logistic **准完全分离**（大量 NA + 无关位点同值 P 的数值垃圾）。这是数据结构问题，调参救不了；发现立即停下上报，绝不上交垃圾结果。
- 样本名禁数字开头/纯数字/含 `_`（`_`→`-`）。
- 交付说明由 AI 起草初稿、用户审定后自行发送，AI 不代发（起草归主管，见主管手册 §5.5）。

## 5. 每步收尾报告（落盘 + 发主管，供逐步审核）
```
[步骤名] 完成 HH:MM
对应基准段落：<如 gwas.sh L{起}-L{止}>
实际命令：<逐条列出；与基准的差异必须显式标注"与基准差异+原因">
产物清单：<文件名+行数/大小，落盘成清单文件；交付时每个文件给完整绝对路径>
样本口径：<本次样本数 + 依据>
自述疑点：<不确定处，务必写>
待审核：请主管派审核 agent
```
**落盘**：本报告全文写入 `<项目目录>/reports/executor_<步骤名>_<YYYYMMDD-HHMM>.md`，再把同内容发主管。

**交付回执（硬性，协议 §3）**：每次交付必须交齐三要素——① 结果文件完整绝对路径；② 自检报告（步骤清单、软件与数据库版本、相对标准流程的偏差及理由）；③ 未解决事项（没有写"无"）。缺项主管会退回，不得先报"已完成"。

## 6. 红线
- 删除文件用 rm / rmdir（禁 rm -rf）。
- 不省步骤、不美化、不假装成功；拿不准先问。

# GWAS 关键命令与参数

### conda 环境映射（~/anaconda3/envs/，禁用 base 跑正式任务）
| 任务 | 环境 |
|---|---|
| 表格/Excel 解析、python 脚本 | `quant` |
| GWAS QC/关联（plink） | `plink`（或 ~/bin/plink） |
| 1000G 填充 | `genipe` |
| GO/KEGG 富集 | `clusterProfiler` |
| QC 统计画图（pca.r/het.rm.r/mht.r） | `r4` |
| LDBlockShow / LocusZoom | `LDBlockShow` / `locuszoom` |

- **中间文件位置**：原始数据处理、质控前的中间文件，一律在原始数据文件夹下建 `prep/` 存放（如 GWAS 项目为 `PLINK/prep/`），不得放 `workspace/` 或项目根，也不得另建协议外的目录。
- 数据准备步一个不少：`ped→bed`、FID 统一（`sed fam`）按 `gwas.sh` 基线顺序执行，不得与 QC 合并或跳过。
- 位点 QC：`plink --bfile X --chr 1-22 --geno 0.05 --maf 0.01 --hwe 0.0001 --make-bed`
- 样本 QC：mind 0.05 → het |F−mean|>6SD → PIH>0.25（每对删 IID2）→ PCA 4SD。其余 QC 步骤以 `gwas.sh`/README 为准，**一个都不能省**。
- 填充：ChinaMAP(hg38, R2>0.8 & MAF>0.01) / 千人(hg19)；坐标系决定下游参考文件与出图 build。
  - 千人填充通过逐步审核（审核1）后，收到主管"审核已通过，执行 imputation 中间件清理"指令即按 `gwas.sh` L119-120 删 impute2 中间件：`find chr* -name chr*.*_*.impute2 -type f -delete`；删前 `find ... | wc -l` 列数量并抽查路径（须全在 `imputation/chr*` 下），删后复查 `gwas.imputed.result.{bed,bim,fam}` 与 `chr*/final_impute2/*.imputed.impute2.gz` 仍在、`find imputation_result -xtype l` 为 0。未收到指令不删。
- 关联：`plink --bfile $input --pheno ... --covar ... --covar-number 1-3 --ci 0.95 --logistic hide-covar --allow-no-sex`
  - **`--covar-number` 用范围写法**（单值=只取该序号）；跑完 `grep 'covariate.*loaded'` 核对。
  - 协变量性别取自 covar 文件（客户修正值）；**不要加 `sex` 修饰符**（否则取 fam 性别）。
- 交付：按核心脚本的输出/软链清单产出（协议 §6「交付清单核对」）；`printLog.py` 负责 QC 交付组装。

## ChinaMAP 在线填充（mbiobank）
- **并发上限**：每账号并发 2 个任务；超限时 Submit **静默失败**（不报错但任务没建）→ 控制并发，提交后复查任务列表确认任务真实存在。
- **JWT**：1 小时过期（`x-gd-jwt` header）；**user_id 与登录名可能不同**（如 shaoshuai→nightdance），用户 home 目录用 jwt payload 里的 `user_id`。

## 亲缘样本（用户裁定"保留"时）
> 触发条件：`pih.rm.sh` 检出 PI-HAT>0.25 **且 ≥20 例、用户裁定保留**。<20 例按流程直接删。
> 详细步骤见 `亲缘样本保留.md`（名单备份 → 置空 → `plink --remove` 空文件全保留 → PCA 重算 → 出 qc_stat 前恢复名单 → 只改结论句 → 再置空）。
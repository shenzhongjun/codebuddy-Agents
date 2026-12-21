# GWAS 交付基准

> 适用：GWAS 关联分析项目、纯 imputation 项目的交付整理与验收。交付件清单与判定以
> `gwas/make_assoc_result.py`（整理）与 `gwas/check_gwas_result.py`（检查）实现为准，本文件只写结构与边界。

## 目录名
- 关联分析项目交付根：`gwas_result/`；纯 imputation 项目：`imputation_result/`。
- 分批项目：每个批次根各自生成 `<批次>/imputation_result/`；项目顶层可放指向各批次结果根的聚合软链目录，检查器按真实路径（realpath）去重，聚合壳与批次实体不重复计数。

## 交付态结构（真实目录 + 目录内文件软链）
- 交付目录本身是真实目录，目录内产物文件用软链指回项目内实际产物；新建软链统一相对路径（历史绝对路径软链同样有效，检查器两种都认）。
- `gwas_result/` 顶层：`assoc_<分组名>/`（组名与组数从实际输入发现，不写死）+ `qc/`（由 `printLog.py` 管理）+ `imputation/`（关联项目单面板：1000G 5 件 / ChinaMap 3 件）。
- `imputation_result/` 顶层：面板子目录按面板类型命名——单 1000G → `imputation/`、单 ChinaMap → `chinamap/`、双面板 → `1000G/` + `ChinaMap/`；各配 `qc/`。
- gene_based 位于各组 `assoc_<分组名>/gene_based/`；历史顶层 `gene_based_<分组名>/` 不纳入。
- 附加文件（剂量 VCF、`*.fill_qc_stat.txt`、`threshold_used.txt`、个性化表等）允许保留在交付目录；整理脚本不删，检查器不判错。

## 排除清单（不入交付，出现在交付面即异常）
- `*.log`、`.nosex`、中间 `bed/bim/fam`、索引文件、gene-based 中间件（`gwas.genes.annot/raw`、`gwas.pvals`、`gwas.snploc`）。

## 完整性检查
- `python3 gwas/check_gwas_result.py <项目根目录>`；退出码 0=齐（允许有明确原因的 SKIP，SKIP 不证明上游分析正常）、1=MISSING / BROKEN_LINK / 热点 PDF 缺失、2=参数或输入错误。

# GWAS 交付基准

> 适用：GWAS 关联分析项目。主管核对交付完备性、终审对表、执行体整理交付态，均以本文件为准。

## 目录名
- 关联分析项目交付目录：`gwas_result/`
- 纯 imputation（不做关联）项目：`imputation_result/`

## 交付态结构
- `gwas_result/` 顶层三个软链：`assoc_<分组名>/`、`imputation/`、`qc/`，指向项目内实际产物。
- 各组结果文件清单以核心脚本输出为准（`printLog.py`、`make_assoc_result.py`）。

## 白名单
- 不入交付：`*.log`、`.nosex`、中间 `bed/bim/fam`、索引文件。
- 与同类历史项目交付目录逐项 diff，多与少都报。

## gene-based 基准（九件套）
样张：`/home/zhouyj/work/genotype/BMSW20260417WXX1027-ASAMD-225例-GWAS分析-20260528/assoc/BMSW20260417WXX1027-ASAMD-225例-magma/`
1. `gwas.genes.out`
2. `gwas_gsa.gsa.out`
3. `GO_KEGG/`
4. `Rectangular-Manhattan.P_gene.pdf`
5. `Rectangular-Manhattan.P_gene.png`
6. `string_info.txt`
7. `string_map.txt`
8. `string_PPI.pdf`
9. `string_PPI.png`

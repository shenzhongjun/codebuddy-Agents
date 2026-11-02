---
name: somatic-variant-verification
description: 体细胞突变（SNV/indel）可靠性核查方法论——面板/panel 报告的"阳性突变"落地验证流程：对照 BAM 逐 reads 验证、STR/GC 区伪影识别、CIGAR 级计数、dbSNP/ClinVar 频率取证、biallelic 判定。适用于血肿瘤等临床 NGS 项目中怀疑突变报告不可靠时的独立复核。源于 CEBPA 双突变假阳性案例的完整复盘。
---

# 体细胞突变可靠性核查（somatic-variant-verification）

> 场景：panel/流程报告了某个突变（如 CEBPA 双突变），但 WES/其他 caller 结果不一致，或结论可疑。本 skill 提供独立复核的完整操作路径，目标是给出**有理有据**的真/假阳性结论。

## 核心原则

1. **所有 caller 输出（含结论文件）都只是线索，不是证据**；证据只有两个来源：BAM 里的 reads + 外部数据库。
2. **对照样本是第一裁判**：突变在匹配对照（DZ）中以相近 VAF 出现 → 胚系或伪影；完全不出现在对照 → 才有资格谈体细胞。
3. **STR/同聚物/GC-rich 区的 indel 和低频 SNV 默认怀疑是错排伪影**，直到逐 reads 证明不是。
4. panel 的 muts.xls 在重复区附近的 **All_depth 不可信**（pileup 深度截断），必须以 mpileup/CIGAR 实测为准。

## 标准核查流程（6 步）

### Step 0 摸清样本关系与测序策略
- 确认每个样本是 WES 还是 panel、谁是肿瘤谁是对照（本项目 `DZ`=对照）。
- 查 `stat/output_corr_matrix.txt`（NGSCheckMate）等配对结果。
- **陷阱：跨平台（WES vs panel）样本间相关性天然偏低（~0.75-0.8），不要据此判定"不同患者"**；同平台肿瘤-对照可达 0.98+。样本关系拿不准就问用户。

### Step 1 汇总各方结果
- SpecialAnalysis 结论文件 + muts.xls、snvindel 下 mutect2/vardict/merge、anno 下 VEP。
- 记录每个候选突变的：位置、HGVS（注意 panel 常用未左对齐写法，如 `c.589_590insACCCGC` 实为 `c.584_589dup`）、VAF、覆盖度。
- 注意 caller 自带的 filter 标签：`clustered_events`、`homologous_mapping_event`、`panel_of_normals`、`germline_risk`、`normal_artifact` —— 这些是 caller 自己承认的伪影信号，结论文件却常常无视它们。

### Step 2 BAM 逐位点验证（双路计数）
对每个候选位点，在**全部样本（含对照）**上做两条独立计数，互相校验：

```bash
# 路1：mpileup（注意 -q20 -Q20 过滤；mpileup 默认做 BAQ，会压低重复区 indel 碱基质量，
#       导致 indel 计数偏低 —— 这本身也可用来观察）
samtools mpileup -f $REF -r chr19:33792700-33792800 -q 20 -Q 20 \
    --ff UNMAP,SECONDARY,QCFAIL,DUP sample.bam

# 路2：CIGAR 解析（ground truth，不受 BAQ 影响）—— 用 python 脚本遍历 reads，
#       统计"插入锚点位置+插入序列"的分布直方图（见下文脚本模板）
```

- 深度骤降判断 indel：纯合/高 VAF 插入位点，下一个碱基的深度 ≈ 不带插入的 reads 数。
- **路3（ITD/大插入必做）：soft-clip 接头解析**。ITD reads 在 final.bam 比对层常为 0 条 I CIGAR（被软截断），CIGAR/ mpileup 双路全 0 不代表没有 ITD。正确做法：统计区内 reads 的 (软截断锚点POS, clip序列)，**clip 序列无法回贴参考窗口 = 新接头实锤**；肿瘤 vs 对照各跑一遍计数。原因： tandem dup 的 novel junction 只存在于"jump-back"处，比对器把重复拷贝截掉，信号全在 soft-clip 里（DDN26025701：肿瘤 807+ 条 vs 对照 0 条，而 CIGAR 双路均 0）。
- **参考基因组路径**从流程脚本里找（如 `grep -o "/[^ \"']*\.\(fa\|fasta\)" 脚本.py`），不要猜。

### Step 3 伪影/胚系识别特征清单

| 特征 | 判定 |
|---|---|
| 对照中 VAF 与肿瘤相当（如 2.6% vs 2.3%，或 72% vs 77%） | 非体细胞（胚系或伪影） |
| 相邻 2 个 SNV 的支持 reads 在 pileup 中位置模式完全一致（同一批 reads 双错配） | 错排伪影实锤 |
| STR 区出现多种 ±1 碱基错位的同一 indel 表示（+6 在 33792730/31/32 都有） | 同一事件的对齐抖动 |
| VAF > 50% 且对照也有 | 胚系（STR 区比对偏好可把 50% 推到 70-85%） |
| indel reads MAPQ 高、碱基 Q 高、正反向平衡但对照同样存在 | 胚系/共存多态，非体细胞 |
| caller 标注 `homologous_mapping_event` / `clustered_events` | 强伪影信号 |

### Step 4 数据库取证（外部证据链）
按顺序查，频率是关键：

```bash
# 1) Ensembl GRCh37 REST：区域内已知变异 rsID + clinical significance
curl -s "https://grch37.rest.ensembl.org/overlap/region/human/19:33792700-33792800?feature=variation;content-type=application/json"

# 2) NCBI ESummary（含 ALFA/TOPMed/Korea1K 等全球与东亚频率，最实用）
curl -s "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi?db=snp&id=RSID数字部分&retmode=json"
#   注意 id 只填数字（rs762459325 → 762459325）

# 3) gnomAD GraphQL（常 429 限流，作为补充）
curl -s -X POST https://gnomad.broadinstitute.org/api -H 'Content-Type: application/json' \
  -d '{"query":"query{ variant(variantId:\"19-33792753-A-G\", dataset:gnomad_r2_1){ exome{ac an af} genome{ac an af} } }"}'
```

# 4) ClinVar 判级（esearch 找 ID → esummary 看判级）
curl -s "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?db=clinvar&term=CEBPA+AND+c.247delC&retmode=json"
curl -s "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi?db=clinvar&id=<ID>&retmode=json"

- 判读：**常见（AF>0.1%）即胚系多态**；东亚人群频率（Korea1K/KOREAN）单独看，中国患者尤其参考。罕见但对照中出现的低频信号仍是伪影。
- 别忘了**项目自己的 VEP 注释**（anno/…/anno_vep.txt）——里面往往已经写了 ClinVar 判级（如 Benign/Likely_benign, ClinGen CA209407），只是报告流程没采纳。

### Step 5 基因特异判定逻辑（以 CEBPA 为例）
- biallelic/双突变 = **N 端移码 + C 端 bZIP 且反式**；所有信号挤在 30bp 内的不可能是经典双突变。
- 已知坑：CEBPA exon1 的 HP-repeat STR 多态 **rs762459325**（chr19:33792731-32 +6GCGGGT, hg19；NM_004364.5:c.584_589dup, p.His195_Pro196dup）：Korea1K AF 19%、ExAC 4.5%、ClinVar Benign/Likely_benign（ClinGen CA209407）。见到 p.P197delinsHPP/c.589_590insACCCGC 直接按多态处理。

### Step 6 结论与交付
- 结论必须分级并附完整证据链：每个突变给出"体细胞/胚系多态/伪影"判定 + 对照 VAF + 数据库频率 + caller 标签。
- 明确指出报告/结论文件的错误机制（如：把多态当突变 + STR 区深度截断导致 VAF 虚高 12%）。
- 给出可执行建议：更正报告、把多态加入过滤注释库、必要时 Sanger/片段分析终验。

## 陷阱速查

1. **panel muts.xls 的 All_depth 在 STR 区失真**（本例 DP=847 vs 实际 3457，VAF 虚高 4 倍多）。
2. **mpileup 的 -Q20 会因 BAQ 几乎清零重复区 indel 计数**（91 条高质量 +GAG 只剩 2 条）——两路计数互相校验，CIGAR 解析才是 ground truth。
3. caller 的 GT（pindel 0/0 vs muts.xls 报 12%）可能自相矛盾；以原始 reads 为准。
4. 未左对齐 HGVS 会把同一事件写成多个"突变"（ins/dup、±1 碱基锚点），合并后再判。
5. 跨平台相关性低 ≠ 不同患者。
6. 参考基因组路径从流程脚本 grep，不猜。
7. gnomAD API 429 限流时用 NCBI ESummary（db=snp）替代，频率信息反而更全（含 Korea1K）。
8. **深度剖面法（重复区/侧翼深度比估 VAF）会被扩增子覆盖度梯度废掉**：肿瘤和对照在同一窗口呈同样的深度爬坡，比值法定量完全失真。原因：panel 扩增子各位置覆盖度天然不均匀。VAF 改用接头/事件 reads ÷ 侧翼深度。
9. **caller 的 VAF 口径互不相同**（ScanITD AO/DP、ext caller RVD/RDP、muts.xls Mut_depth/All_depth），同一 ITD 可报 5%~45%。定性只看对照有无，定量必须注明分母口径。
10. **mpileup 在 GC-rich 锚点深度被 BAQ 压制**（实测 chr19:33792404 实深 ~6500 只报 2674，插入 reads 数甚至超过 mpileup 深度）。位点深度一律以 CIGAR 全量计数为准，mpileup 深度仅作参考。
11. dbSNP ESummary 里 STR 位点的 SPDI 字段会列出多种重复数等位（rs762459325 列出 5 种）——这本身就是 STR 多态的佐证；global_populations 字段可能缺失，勿据此判罕见。

## 案例档案（CEBPA 假阳性，2026-10）

DDN26025084：panel 判 CEBPA 双等位阳性（AVJ506）。核查结论——全部 4 类信号均为假阳性：
- +6GCGGGT 85% = rs762459325 胚系多态（两对照 72-77%，pindel/VEP 判 1/1，Korea1K 19%，ClinVar 良性）；
- S190P/P189H 2% = 同批 reads 双错配的错排伪影（对照 0.5-1.5% 也有）；
- P188delinsPS 12% = 深度截断虚高，实测肿瘤 2.6% vs 对照 2.3%，无富集；
- 样本关系：AVJ505=WES / AVJ506=panel / DZ=对照，同一患者（用户确认）。
最终：CEBPA 双突变阴性，报告应更正。

### 案例二（DDN26025701，2026-10-21）：FLT3-ITD + CEBPA 双突变均为真（阳性复核成立）

样本 AVK584（骨髓，NBAP panel，~6500x）/ 对照 AVK584DZ，hg19。报告 FLT3-ITD 阳性 + CEBPA 双等位阳性，独立复核**均真**：
- FLT3-ITD：chr13:28608217-28608276 60bp TDUP（JM 区）。CIGAR/mpileup 双路 0 条插入 → soft-clip 接头解析：肿瘤 807+ 条（clip 末 12mer=TTCTCTGGCGTA 不回贴参考），对照 0 条。8 条 caller 表示共享同一 EYDLKWEFP motif = 同一事件的比对摆位。克隆 VAF≈20-25%（muts.xls 44.7% 偏高，口径问题）。
- CEBPA N 端 c.247delC p.Q83fs（33793074）：肿瘤 46% vs 对照 0.2%，ClinVar 988381 = Pathogenic/Likely pathogenic。
- CEBPA C 端 c.917_918insGCG p.R306dup（33792404，bZIP 基本区，框内）：肿瘤 43% vs 对照 0.2%，ClinVar 未收录。
- +6GCGGGT（33792732）：肿瘤 62% = 对照 63% → rs762459325 胚系多态（同案例一），不计入突变。低频 0.2-2.3% calls（S190P/P189H 等）为 STR 区伪影。
- 启示：与案例一同款 muts.xls，但这次是真阳性——**同一套流水线在两个项目一个假阳一个真阳，逐 reads 验证才是唯一裁判**；双等位 trans 相位 670bp 读长跨不过，按 Shih 2008 规律（N+C 双突变均为反式）+ VAF 口径支持。

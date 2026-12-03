# ConceptMap 发布决策

日期：2026-09-24

## 决策

关系语义审核已完成。`relatedto` 按映射的结构证据逐条替换，**`umls-rxcui-atc-crosswalk`
与 `crosswalk_seed_public` 发布为 `active`**，其余 9 个保持 `draft`，阻塞原因记录在资源上。
重复资源与废弃编码已清理，ICD-10-CN 与伪 ATC 归属已修正，五个中文 CodeSystem 由 crosswalk
派生、四个国际 CodeSystem 由 UMLS 导入，ConceptMap 由 13 个降为 11 个。

**无法校验的目标行：160,679 → 0。**

判定逻辑见 [`ops/review_conceptmaps.py`](../../ops/review_conceptmaps.py)，
结构审计见 [`ops/audit_conceptmaps.py`](../../ops/audit_conceptmaps.py)。

## 审核推翻了原首批候选

原审计把系统 URI（`http://www.whocc.no/atc`）与 `terminology_concept` 的短名（`ATC`）
直接比较，缺失目标数全部失真（13 个映射都显示 100% 缺失）。纠正后，原候选三个映射里有
两个不应发布。

### `rxnorm-snomed-crosswalk`：不能发布

37,196 条映射的目标只有 **2 个** SNOMED CT 编码：`105590001`（Substance）与
`763158003`（Medicinal product）。二者都是顶层分类，不是具体药品概念
（`collapse_ratio` = 5.4e-05）。该文件断言"某 RxNorm 编码属于哪一类"，不是可翻译的等价映射。
迁移还把每行 RxNorm 药品名复制到分类编码的 `display` 上，产生 17,552 条错误显示名
（`105590001` 显示为 "mesna 100 MG/ML Injectable Solution"）。

处理：关系改为 `wider`，`display` 改为目标概念自身名称，保持 `draft`。若发布，
`$translate` 会对任何药品编码都返回一个泛化分类。

### 10 个映射是 identity 表，不是 crosswalk

含两个 ATC 候选，全部 100% 为"同系统、同编码"自映射：`drug-atc-l5`(67)、
`nhsa-drug-atc`(262)、`nhsa-drug-code`(703)、`nhsa-icd10cn`(45,931)、
`icd10-clinical-alias`(3,749)、`nhsa-tcm-code`(9,030)、`icd11-mms`(13,296)、
`high-risk-class`(64)。

这些文件的实际载荷是 `aliases`（中英文药名、临床别名），由 `name_lookup.py` 消费；
作为 ConceptMap 只能把输入编码原样返回。关系改为 `equal`，保持 `draft`。别名应迁移为
CodeSystem designation。

### `umls-rxcui-atc-crosswalk`：已发布

唯一真正的跨系统映射：3,107 个 RxNorm 源 → 3,744 个互异 ATC 编码，按共享 UMLS CUI 关联。

- 3,739 条目标为 ATC 五级编码 → `equivalent`（UMLS 断言同一物质）。
- 5 条目标为 ATC 分组编码（`B03B`、`H01CA`、`C02AA`、`J07AF`、`J07AJ`）→ `wider`。
- 385 个源对应多个 ATC 编码，属 ATC 一物质多编码的设计（mesna = `V03AF01` +
  `R05CB05`），逐条保留 `equivalent`，`$translate` 返回全部 match。
- 原"6 条缺失目标"实为 5 条分组编码 + 1 条 `J06BD07`（casirivimab/imdevimab）。
  后者不在已加载的 ATC 2026 版中，属 CodeSystem 覆盖缺口而非映射错误，予以保留。

## CodeSystem 阻塞项已全部清零

`~/git/data` 下有 UMLS 2026AA full（`MRCONSO.RRF` 已解压）。`hl7/CodeSystem-icd10.json`
与 `CodeSystem-MeSH.json` 是 `content: not-present`——只有声明、零概念，不可用。真实来源是
UMLS，[`cli/umls_codesystem_import.py`](../../src/unicare_terminology/cli/umls_codesystem_import.py)
按 SAB 导入：

| SAB | 系统 | 概念 | 说明 |
|---|---|---|---|
| `ICD10` | `ICD_10` | 12,318 | WHO 版（`ICD10_2016`），**不是** `ICD10CM`/`ICD10AM` |
| `MSH` | `MESH` | 355,278 | `MSH2026_2026_01_09` |
| `ATC` | `ATC` | 7,000 | 补德国 GKV 版缺的编码（含 `J06BD07`） |
| `RXNORM` | `RXNORM` | 228,042 | 含退役 RXCUI，与 crosswalk 的构建来源一致 |

display 取 MRRANK 词型顺序的首选词（PT 优于 ET/SY），其余原子作为 designation，
所以按任一名称查询都能命中。`content` 标 `fragment`：UMLS 的投影不等于该分类自身的发布。

SAB 选择是要点：MRCONSO 里 `ICD10`、`ICD10CM`、`ICD10AM` 并存且编码不一致，
`high-risk-class` 那 19 条是 WHO 编码，只有 `SAB=ICD10` 能填。已验证
`I10` = "Essential (primary) hypertension"（WHO 用词），且无 CM 的无点编码形式。

**结果：全部映射的无法校验目标行从 160,679 降到 0。** 未解析源编码从 18,484 降到 1,463，
且全部落在 draft 的 `rxnorm-snomed-crosswalk` 里（该映射本就不发布）。两个 active 映射
两端 100% 可校验。

### 历史记录：此前的 CodeSystem 缺口（已解决）

原先 `ICD_10`、`ICD_10_CN`、`ICD_9_CM3_CN`、`ICD_11`、`DRUG_CODE_CN`、`MESH` 在
`terminology_concept` 中零条概念，7 个映射的目标编码无法校验。

本地没有 NHSA/WHO release 工作簿（`packages.external.xlsx` 也不存在），但 crosswalk 文件
本身每行都带编码 + `aliases` 中文名——这正是 CodeSystem concept + designation。
[`cli/build_cn_codesystems.py`](../../src/unicare_terminology/cli/build_cn_codesystems.py)
由这些受治理文件派生出四个 CodeSystem，共 68,344 个概念、108,220 条 designation：

| 系统 | 概念 | designation | 来源 |
|---|---|---|---|
| `ICD_10_CN` | 32,726 | 62,231 | nhsa-icd10cn + icd10-clinical-alias + high-risk-class |
| `ICD_9_CM3_CN` | 13,292 | 23,454 | nhsa-icd10cn |
| `ICD_11` | 13,296 | 13,296 | icd11-mms |
| `DRUG_CODE_CN` | 9,030 | 9,239 | nhsa-tcm-code |
| `DRUG_CLASS_CN` | 11 | 512 | nhsa-drug-code |

`content` 标为 `fragment`（覆盖范围取决于 crosswalk 引用了什么，不是完整分类），版本号内嵌
来源文件 sha256，每个资源记录来源文件与 `mapping_source`。

**`ICD_10` 与 `MESH` 不从 crosswalk 派生**：文件里只有 19 条国际 ICD-10 和 2 条 MeSH
编码，数量远不足以充当 CodeSystem。这两个系统改由上述 UMLS 导入填充。

这一步把无法校验目标行从 160,679 降到 22，其余由上述 UMLS 导入清零。

## ICD-10-CN 系统归属已修正

NHSA 文件把国临版编码声明为 `ICD_10`，文件头自己记录了这点："codes are ICD-10-CN …
emitted as system ICD_10. Fine for alignment and review; not interchangeable with WHO
ICD-10 for billing." 这让 45,931 个在 WHO 版里不存在的编码被当成可校验的国际编码。

归属由编码形态判别（[`models.resolve_icd_system`](../../src/unicare_terminology/models.py)）：
CN 编码带三位小数（`A00.000`）、`x` 占位（`A33.x00`）、临床扩展后缀（`A00.100x001`），
可带剑号/星号（`A01.002+G01*`）；WHO ICD-10 小数不超过两位。全量数据上
36,396 条归 `ICD_10_CN`，19 条真国际编码（`Z88.0` 药物过敏史、`D66` 血友病 A、`N19`
肾衰等人工策划项）原样保留。

判别器接在两条消费路径上——`loader.py`（运行时 name_lookup）与
`cli/import_crosswalks.py`（迁移器），否则两者会不一致。`high-risk-class` 是唯一的真混合
文件，现在正确拆成 8 条 CN + 19 条国际。受影响资源已重新导入
（`ops/cleanup_conceptmaps.py --reimport-icd`）。

## 已处理的数据缺陷

见 [`ops/cleanup_conceptmaps.py`](../../ops/cleanup_conceptmaps.py)。两者都是 `draft`、
从未被 `$translate` 提供，因此直接删除；`retired` 会暗示曾发布过的资源被撤回。

1. **重复资源已取一份（两对）。** `nhsa-drug-code-crosswalk` 两份文件 sha256 完全相同
   （`d961381a…`）。`nhsa-icd10cn-crosswalk` 两份编码集**完全相同**（同样 45,931 条，
   交集 32,639 + 各自 13,292），唯一区别是 `data/releases/` 那份把 13,292 条
   ICD-9-CM3 手术编码（`00.0100` 这类）错标成 `ICD_10`，`src/` 那份正确拆成
   `ICD_9_CM3_CN`——所以不是"两个待定版本"，而是原版与修正版。镜像只打包 `src/`
   （见 Dockerfile），两份都保留 `src/` 资源，删除 `data:releases:` 资源及重复文件。
   ConceptMap 由 13 个降为 11 个。
2. **废弃编码已删除。** `crosswalk_seed_public` 的贝伐珠单抗原为 `L01XC07`，该编码在
   2021 年 ATC 重构（VEGF/VEGFR 抑制剂移入 `L01FG`）中废弃。种子文件改为 `L01FG01`；
   因版本号内嵌文件 sha256，旧版本（`…9dd9a607`）整条删除，新版本
   （`…2f77c0fb`）重新导入。`L01FG01` 存在于已加载的 ATC 2026 版，该组缺失目标由 1 降为 0。

## ATC 归属已修正（13 条伪 ATC）

`nhsa-drug-code-crosswalk` 的 13 条缺失目标不是 ATC 覆盖缺口，是两类不同的问题：

- **2 条真废弃**：`L01XC`（单抗）、`L01XE`（激酶抑制剂）在 2021 年 ATC 重构中移入
  `L01F`/`L01E`。已加载的 ATC 2026 版 `L01X` 下有 XA/XB/XD/XF/XG/XH/XJ/XK/XL/XM/XU/XX/XY，
  独缺 XC/XE，证实了这点。改为重构后继，原码留在 `retired-code` extension 中可审计。
- **11 条从来不是 ATC**：`V02D`、`V20A` 连父类都不存在；`C02CX`、`H01BX`、`J07XX`、
  `R05XX`、`S01LX`、`V04CW` 是医保对真实 ATC 父类的自建扩展。归入新系统
  `DRUG_CLASS_CN`，而不是冒充 ATC。

这 13 行带着 575 条中文药名，其中 573 条在其他任何文件中都不存在（已逐条核对），
所以**不能删行**——`resolve_atc_code` 改的是系统归属，不丢数据。`DRUG_CLASS_CN`
的 11 个概念带 512 条 designation。

修正后 692 条留在 ATC，缺失目标由 13 降为 0。

## `terminology_mapping` 的 973,056 行已归位

根因比"取值非法"更深：这些**根本不是 crosswalk**。源和目标是**同一个**代码系统
（`SNOMED_CT`→`SNOMED_CT`、`RXNORM`→`RXNORM`），真实语义在
`properties->>'relationship'` 里——`is_a`、`has_ingredient`、`has_dose_form` 等 16 种。
`terminology_relationship` 就是为此存在的表，另外三个 importer 已经在用它。

所以修法不是把 `related` 改写成 `relatedto`，而是把行搬到正确的表——那里不需要
臆造任何 equivalence。`pg_store.import_relations` 已改写；
[`ops/migrate_ontology_relations.py`](../../ops/migrate_ontology_relations.py) 迁移既有数据：

- 946,429 行搬入 `terminology_relationship`（25,014 → 971,443），16 种关系类型全部保留。
- 26,627 行端点概念未导入，外键无法满足，搬不动。这些行**不删**（删掉就丢了关系存在的
  唯一记录），取值修正为合法的 `relatedto` 并标记 `pending_relationship_migration`；
  概念补齐后重跑即可搬移。脚本幂等。
- 非法 equivalence 取值：973,056 → **0**。

UMLS RxNorm 导入（`7142e15`）补齐了端点，重跑前先修了脚本两处缺陷：

- **端点必须在同一个概念版本上解析。** `terminology_concept` 以 (system, code, version)
  为键，RXNORM 现有两个版本（原生 `20260601` 与 UMLS 子集），只按 system+code 连接会同时
  命中两边，把一条关系扇出成表里别处都不存在的跨版本边。mapping 行自带的 version 也不能
  当键用：rxnorm 关系标着 `20260601`，但端点只在 UMLS 子集里同时存在——它们引用的 RXCUI
  原生 importer 从未加载。现在 source 与 target 互相钉在同一 version 上，实际解析到的
  版本记进边的 `resolved_concept_version`，让这个偏差保持可见。
- **`DELETE_MOVED` 与 `MOVE` 谓词不一致**：前者不校验版本，会删掉从未插入的行（静默丢数据）。
  两者现共用同一个 `RESOLVED` 子查询。`LEGALIZE` 原先以 `equivalence='related'` 为键，第一次
  运行后该取值已不存在，重跑即空操作；改以 `map_url` 为键。

重跑结果：23,237 行搬入（971,443 → **994,680**），`terminology_mapping` 26,627 → **3,390**。
跨版本边 **0**，跨系统边 **0**。剩 3,390 行（3,207 SNOMED + 183 RXCUI）在任何已加载版本里
都凑不齐两个端点，仍按原则保留并标记。

## 六个 identity 映射已退役

八个 draft 的阻塞理由本是同一句：每行都是 identity 映射（同系统同代码），作为 ConceptMap 只能把
输入代码回显一遍，真实载荷是 `aliases`，该进 CodeSystem designation。这个迁移现已完成，于是
[`ops/retire_migrated_crosswalks.py`](../../ops/retire_migrated_crosswalks.py) 逐文件核算覆盖率，
**只有每一条别名都能在它命名的概念上查到**才退役：

| 文件 | 别名 | 未覆盖 | 处置 |
|---|---|---|---|
| `nhsa-icd10cn-crosswalk` | 81,152 | 0 | retired |
| `icd11-mms-crosswalk` | 13,296 | 0 | retired |
| `nhsa-tcm-code-crosswalk` | 9,239 | 0 | retired |
| `icd10-clinical-alias-crosswalk` | 8,310 | 0 | retired |
| `nhsa-drug-atc-crosswalk` | 524 | 0 | retired |
| `drug-atc-l5-crosswalk` | 134 | 0 | retired |
| `nhsa-drug-code-crosswalk` | 16,608 | **2,643** | 留 draft |
| `high-risk-class-crosswalk` | 218 | **185** | 留 draft |

后两个不能退役。`nhsa-drug-code` 的 2,643 条派生名没有可挂靠的产品（见第 5 条）；
`high-risk-class` 是**手写**文件，其 header 自陈存在理由就是生成目录没有这些名字——药品类名
（糖皮质激素）、过敏陈述（头孢菌素类药过敏）、拼写变体（环孢素A）。删任何一个都会丢掉这些名字
存在的唯一记录。

取 `retired` 而非删除，遵循 FHIR 发布生命周期：资源与历史仍可读，而 `resource()` 在不指定
version 时本就只接受 `status='active'`，所以退役映射不会被误用于翻译（已验证：`$translate`
对它报 404，两个 active 映射不受影响）。ConceptMap 现为 **3 active / 3 draft / 6 retired**。

## 仍需处理的数据缺陷

1. ~~**aliases 应迁为 CodeSystem designation。**~~ 五个 CN 系统的 designation 已由
   `build_cn_codesystems.py` 写入（108,732 条）。ATC 由
   [`ops/migrate_atc_designations.py`](../../ops/migrate_atc_designations.py) 完成——ATC
   不需要 build，概念已在库中（`2026` 9,148 条、UMLS 7,000 条），缺的只是别名。

   **只有 ATC 第 5 级可以做 designation。** L5 是化学物质，别名即同义词；L1–L4 是治疗**类**，
   而别名表把商品名挂在类上：`nhsa-drug-code-crosswalk.yaml` 在 `J01MA`（氟喹诺酮类）下列了
   367 个名字，万夫洛是该类中的一个**产品**，不是这个类的另一种说法。把它记成 designation
   等于断言类与产品是同一概念——正是 `drug-atc-l5-crosswalk.yaml` 要防的那种融合（按 L01CD
   取键会把紫杉醇和多西他赛融成一个）。故 16,220 条 L1–L4 别名**计数后跳过**，不迁移；另有
   512 条属 `DRUG_CLASS_CN`，由 CN 构建器负责。

   实际写入：312 个 L5 代码、649 条 designation，两个 ATC 版本各更新 312 个概念；UMLS ATC 的
   CodeSystem 资源同步新增 586 条（资源侧与概念侧最终都是 970 概念 / 1,244 条，一致）。
   语言逐条判定（312 中文 + 329 英文），`display` 从不被别名覆盖。`2026` 版本没有带 concept
   数组的 CodeSystem 资源，如实报告而非凭空造一个。

   那 16,220 条 L1–L4 别名的归宿见第 5 条。写入后发现读路径也缺一环，已一并修（见第 4 条）。
2. **1,463 条 RXCUI 无法解析**，全部落在 draft 的 `rxnorm-snomed-crosswalk` 里。
   ~~属版本时序差~~ —— UMLS RxNorm 导入后复核，这个解释站不住：

   - 只有 **48** 条高于已加载的最大 RXCUI（2743413），谈得上"更新"；其余 **1,415** 条都在
     最大值以下，包括 RXCUI `0` 和一批三位数代码。
   - 逐行核对源文件：1,463 条中 **1,460 条**在 UMLS 2026AA `MRCONSO.RRF`（228,042 个 RXNORM
     代码，导入时未做任何过滤）与 RxNorm 06/2026 `RXNCONSO.RRF`（82,429 个 RXCUI，任意 SAB）
     里都不存在。`0` 不是合法 RXCUI。

   所以它们不是"比 UMLS 更新的 RXCUI"，而是**在任何已挂载发布里都无法核验的标识符**，来源是
   2026-07 OWL pilot 自身（版本串即 `Pilot-Defined-RxNorm`）。这不改变发布决定：该映射本就因
   37,196 → 2 个 SNOMED 顶层类塌缩而不可发布（见上），1,463 从来不是它的阻塞原因；但把原因
   记成版本时序会让人误以为挂载新发布就能解决。
3. **3,334 行待迁移关系，且原因与此前记载不同。** 原记"疑似未挂载的 SNOMED 扩展模块"——**错了**。
   2,255 个缺失端点在已挂载的 `Snapshot` 里**全部存在且 active**，差异全在导入器自己的可采纳判据：

   | 数量 | 原因 |
   |---|---|
   | 1,913 | 元数据/属性语义标签（`attribute` 1,193、`namespace concept` 337、`foundation metadata concept` 306…） |
   | 272 | FSN 以 `Retired` / `X-` 开头 |
   | 51 | 其他可采纳规则 |
   | 19 | **本该收却没收** |

   前 2,236 条是**正确的**排除，且这些关系**永远不该迁移**：`Etiology (attribute)`、
   `MAY BE A (attribute)` 是发布自身逻辑定义的**边标签**，不是临床概念。`importers/snomed.py`
   的 docstring 已记录把它们当检索词有害（"With" 抢占了 planner 的实体槽位）。

   那 19 个是真缺陷：一段连号的脊柱活动度 finding（`298430001`…），按导入器自己的谓词可采纳却
   不在库中——全库对账正好差 19（383,874 可采纳 vs 383,855 已入库）。成因是导入之后判据收紧造成的
   漂移，故新增 [`ops/reconcile_snomed_concepts.py`](../../ops/reconcile_snomed_concepts.py)
   做**对账**而非重导（重导要为 19 行重写 383,855 行）。反向漂移（库中有、现判据已拒）为 0，
   且只报告不删除——库中概念可能正被某个 mapping 或 relation 引用。

   补齐后重跑迁移：又搬走 56 条关系（994,680 → **994,736**），待迁移 3,390 → **3,334**
   （3,151 SNOMED + 183 RXCUI），剩下的端点就是上表那 2,236 个元数据概念，按设计不收。

4. ~~**`$lookup` 不返回 designation。**~~ 已修。`pg_fhir.lookup` 原先只返回
   `name`/`version`/`display`，库里 11 万余条 designation（CN 108,732 + ATC 649 + UMLS 既有）
   一条都读不出来——写进库却无法按别名查询，等于没迁。现在 designation 作为 parameter 返回，
   且不把 `display` 重复成自己的 designation。

   同时修了第二个缺口：CN 系统的规范 URL `urn:unicare:codesystem:<NAME>`（即
   `build_cn_codesystems.py` 发布、客户端从 CodeSystem 上读到的那个）此前无法解析，只有裸名
   可以；另补上 MeSH 的 URL 别名。

   第三个缺口在导入西药产品后暴露：版本歧义原先按**系统**判定，只要系统有多版本就一律 409。
   `DRUG_CODE_CN` 现在有两条**互不相交**的码轴（`Z` 中成药来自 crosswalk、`X` 西药来自医保
   registry），一个 code 只可能在其中一条里，所以歧义改按**该 code** 判定；真正跨版本的 code
   仍然 409。顺带把"系统存在但无此 code"与"系统/版本不存在"区分成两种 404。

5. **16,220 条挂在 ATC 类上的商品名已有归宿。** 这是上面第 1 条故意跳过的部分，按规范落到三处，
   不是一处。新增 [`cli/nhsa_drug_import.py`](../../src/unicare_terminology/cli/nhsa_drug_import.py)。

   根因不是"载荷放错了表"，而是**生成时丢了标识符**：`nhsa-drug-code-crosswalk.yaml` 的构建脚本
   只输出 `from_code[1:6]`（ATC 第 4 级），把 23 位医保编码的其余部分扔了，因为当时的消费方
   （high-risk gate）只需要类。名字从来不是问题，产品码才是——源目录每一行都带完整编码。

   所以照 `umls_codesystem_import.py --mrconso` 的模式**直接读挂载的发布文件**，绕开派生 YAML：

   - **产品概念**：`DRUG_CODE_CN` 新增 5,926 个 `X`（西药）概念，键取 **11 位前缀**。这个粒度不是
     我定的——`build-nhsa-tcm-code-crosswalk.py` 为 `Z` 码实测过，我在 `X` 码上重跑同样测量后一致：
     23 位是 SKU（5,888 个名字跨多码）、13 位会把一个产品劈开（526 个）、11 位的碰撞是同一产品的
     不同剂型（`XA02ADL183A` → 铝碳酸镁咀嚼片 / 铝碳酸镁片），本就该合为一个概念。与既有 9,030 个
     `Z` 概念同键。
   - **名字作 designation**：17,422 条，逐条记录来源列（`注册名称` / `商品名称` / `医保药品名称` /
     `医保中文名称` / `招标药品通用名`）。`商品名称` 是营销字符串，保留但来源可辨；
     `分包装企业名称` 是企业名，排除。`注册名称` 优先占 display。
   - **产品 → 类作 ConceptMap**：`urn:unicare:conceptmap:nhsa-drug-code-to-atc`，5,926 行，
     equivalence 全为 **`wider`**。R4 的 equivalence 是**从目标侧**陈述的（`narrower` 意为目标比源窄），
     产品映到类，目标更宽，所以是 `wider`。类同样过 `resolve_atc_code`：退役的 L01XC/L01XE 归到
     继承组，11 个医保自造类归 `DRUG_CLASS_CN`，因此映射按目标系统分两个 group（ATC 5,646 +
     DRUG_CLASS_CN 280）。**不可核验目标行 0**，故直接 `active` 发布。

   派生名**不编码**。旧构建脚本剥剂型、剥盐前缀、剥酯类造出的 4,926 个名字在任何源列里都不存在
   ——它们不是目录条目，给它们编码就是凭空造精度。其中 2,226 个是某一个产品名的唯一前缀，作
   designation 挂上；694 个前缀匹配多个产品、2,006 个匹配不到，如实计数，不猜宿主。

   `nhsa-drug-code-crosswalk` 这个 draft **不 retire**：16,608 个类级名字里 13,965 个已成为某个
   产品的 designation，但剩 2,643 个（歧义 694 + 无宿主 2,006）只存在于该文件里，删了就丢了这些
   名字存在的唯一记录。其阻塞原因已改写并记入资源 extension：不再是"载荷该进 designation"，而是
   "这 2,643 个名字没有可挂靠的产品"。

6. **LOINC designation 已导入，且"无 LOINC 发布"的记载是错的。** `~/git/data/Loinc_2.82` 是
   完整官方发布，库里 109,325 个概念本就来自它——只是 `AccessoryFiles/` 从未被读取，于是这些概念
   只有 `LONG_COMMON_NAME` 一个 display、**designation 为 0**，任何别名都查不到。DATABASE.md
   已更正。新增
   [`cli/loinc_designation_import.py`](../../src/unicare_terminology/cli/loinc_designation_import.py)，
   取三路共 **256,006 条**，覆盖 96,597 个概念：

   - `SHORTNAME` 93,680 条。它本就存在 `properties.shortName` 里，但 `$lookup` 读不到它——
     这是检验系统实际打印的形式（`Cerebral a Middle Vmax sys DOP`）。
   - `ConsumerName.csv` 66,951 条患者友好名。
   - 中文 `COMPONENT` 95,375 条，**标注为组分轴而非概念别名**。中文变体是本发布中唯一没有完整
     译名的主要语言：21 个变体文件实测，zhCN 为其全部 95,399 行填了 `COMPONENT` 和
     `RELATEDNAMES2`，完整名列一条没填。所以 `血流速度.收缩期.最大值` 是
     "Cerebral artery middle Peak systolic flow velocity US.doppler" 的**组分**，不是它的同义词；
     若记成普通 designation，查组分就会命中一个具体测量项。它以 `use=COMPONENT` 存储，
     `RELATEDNAMES2` 整列跳过——那是检索词堆，个别单元格里塞了一整句定义。

   另外 20 种语言（94.5 万行）不导：数据本身没问题，但本部署服务中文与英文临床文本。

7. **313,141 个空 designation 数组已清除。** `umls_codesystem_import.py` 在 CodeSystem 资源侧
   有 `if entry["designations"] else {}` 守卫，概念行侧却无条件写键，于是 RXNORM 162,030、
   MESH 133,950、ICD_10 11,131、ATC 6,030 个概念带着 `designation: []`。

   没有任何读取因此出错——`pg_fhir.lookup` 遍历数组，空数组自然不产生 parameter——但凡按
   `properties ? 'designation'` 计数的地方都会把这些概念报成"有 designation"。这不是假想：
   ATC 别名迁移那一轮，它让 970 个真有 designation 的概念读成了 7,000。

   三个 importer 的写入点全部补上守卫（CN 与 NHSA 两处实际未产生空数组，但同样写法，补齐以防回归），
   [`ops/drop_empty_designation_keys.py`](../../ops/drop_empty_designation_keys.py) 清掉已写入的
   313,141 条：只删空数组、只删这一个键（`properties` 还存着 `sab`/`tty` 等属性）。清理后空数组
   **0**，而有 designation 的概念数（460,687）与 designation 值总数（1,175,205）一条未变。
   `?key` 与 `nonempty` 现已处处相等。

## 验证

- `$translate` rxcui 74 → `D02BA01`，`equivalence` = `equivalent`。
- `$translate` rxcui 44 → `V03AF01` + `R05CB05`，两条 match。
- draft 映射在不指定 version 时正确拒绝（`resource()` 要求 `status='active'`）。
- 重复 URL 已消失，任何 ConceptMap 中不再出现 `L01XC07`，种子只剩新版本。
- `$translate` rxcui 253337 → `L01FG01`（`equivalent`）、ICD-10 `I10` → MeSH `D006973`
  （`relatedto`），两个 active 映射均正常服务且 equivalence 可区分。
- `high-risk-class` 拆成 8 条 `ICD_10_CN` + 19 条国际 `ICD_10`，无一条 CN 编码留在 WHO 系统下。
- 两个 active 映射两端 100% 可校验（`missing_target_rows` 与 `missing_source_codes` 均为 0）。
- WHO 版校验：`I10` = "Essential (primary) hypertension"，且无 ICD-10-CM 的无点编码形式。
- 审计记录已写入 `terminology_change`：`conceptmap-relationship-review`、
  `conceptmap-duplicate-removed`、`conceptmap-retired-code-removed`、`conceptmap-reimported`、
  `conceptmap-icd-reattributed`、`codesystem-derived-from-crosswalks`、
  `codesystem-imported-from-umls`、`ontology-relations-removed-from-mappings`。
- 127 项测试通过；`test_umls_codesystem_import.py` 锁定 SAB 选择（WHO 版而非 CM/AM）。

明细见 [`reports/conceptmap-audit.csv`](../../reports/conceptmap-audit.csv) 与
[`reports/conceptmap-review.json`](../../reports/conceptmap-review.json)。

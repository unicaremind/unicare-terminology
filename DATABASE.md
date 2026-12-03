# unicare-terminology 数据库

`unicare-terminology` 使用独立 PostgreSQL 数据库，并启用 `pgvector`；不依赖 AGE。初始化执行 `db/migrations/001_terminology.sql`。

环境变量：`DATABASE_URL=postgresql://.../unicare_terminology`。

外部官方词表发布目录约定（均属于外部授权数据，不提交 Git，部署时通过只读卷挂载到 `/mnt/terminology-releases`）：

- SNOMED CT（RF2 Full / Snapshot）：`/mnt/terminology-releases/snomed-ct/`
- RxNorm Full（RRF）：`/mnt/terminology-releases/rxnorm/rrf`（含 `RXNCONSO.RRF`、`RXNREL.RRF`、`RXNSAT.RRF`）
- UMLS（RRF）：`/mnt/terminology-releases/umls/`（用于 LOINC/ATC 交叉词表导入）
- LOINC（官方发布包）：`/mnt/terminology-releases/loinc/`（含 `LoincTable/`、`LoincTableCore/` 与 `AccessoryFiles/`）
- WHO / 本地 ATC 发布包：`/mnt/terminology-releases/atc/`（如采用区域报销版需在元数据中标注实际来源版本）

导入策略：原始发布文件留在授权数据目录；导入器写入 `terminology_concept`，映射写入 `terminology_mapping`，FHIR 资源和发布记录写入 `terminology_resource` / `terminology_change`。

## PostgreSQL FHIR reads

`DATABASE_URL` or exported `POSTGRES_HOST` / `NODE2_IP` enables database reads
for `$lookup`, `$expand`, `$validate-code`, and `$translate`. The default database
for POSTGRES configuration is `unicare_terminology`.

`$translate` requires `url` identifying an imported ConceptMap. `conceptMapVersion`
selects the map version; `version` selects the source CodeSystem version.
`targetsystem` (and compatibility alias `targetSystem`) restricts the target.
ConceptMap JSON can be imported with `cli.import_fhir`; the operation reads the
complete resource so equivalence and version information are preserved.
Internal SNOMED/RxNorm relationship rows in `terminology_mapping` are not
translation maps. Conditional mappings, reverse translation, unmapped rules,
and ValueSet-scoped translation currently return an explicit error.

ValueSet expansion currently evaluates supported compose definitions from stored
JSON, not the incomplete `terminology_valueset_member` projection. Supported filters
are `=`, `in`, `not-in`, `regex`, `exists`, `is-a` and `descendent-of`. Missing
FHIR CodeSystem resources for LOINC and SNOMED CT can fall back to their imported
concept tables. Explicit versions are enforced; unversioned requests require a
single imported version. Imported hierarchy filters require stored `is_a` relations
and fail if unavailable. LOINC filters support the imported axes (including their
uppercase release field names); other unsupported properties fail explicitly.
Concept reads use batches of 2,000, although expansion still holds the evaluated
membership in memory. Lifecycle composition remains unsupported. Administration/publication APIs
and resource listing remain backed by the file catalog pending migration.

Compose unions deduplicate identical system/code members. An unversioned duplicate
does not conflict with an independently included versioned member: the versioned
witness is retained. Two different explicit versions of the same member still
fail. The materialization report records available release metadata separately
for absent resources, non-active releases and missing requested versions; it
does not activate draft/retired resources or substitute another release.

`ops/import_fhir_core_dependencies.py` fills explicitly selected, absent CodeSystems
from the pinned official `hl7.fhir.r4.core` 4.0.1 package. It requires the archive
SHA-256, exact canonical URLs, active status and complete content, defaults to
audit mode and applies resources/concepts/relationships atomically with `--apply`.
Existing canonical resources are never replaced or given a second active release.
The imported v2-0350, v2-0351, v2-0456 and v2-0895 systems are version 2.9, with
79, 13, 7 and 5 concepts respectively. Their online expansions match the official
package exactly; see `reports/fhir-core-dependency-import.json` for provenance.

### SNOMED active hierarchy

`ops/import_snomed_hierarchy.py --release <RF2 directory> --version <snapshot date>`
audits the same-version active Concept, English Description and inferred Relationship
snapshots. Add `--apply` to insert missing active concepts with their official FSNs
and all active `is_a` edges in one transaction. Existing concept displays are
preserved. This completes the terminology vocabulary beyond the retrieval importer's
admission rules; it does not fabricate terms for missing endpoints. File SHA-256s,
counts and a change event record provenance. Any unresolved endpoint aborts the import.

Apply `db/migrations/003_relationship_parent_index.sql` to support parent-to-child
traversal. Imported hierarchy filters fetch only their intersected subtrees.
The 20260301 US snapshot now has 386,110 active concepts and 641,727 `is_a` edges;
see `reports/snomed-hierarchy-import.json` for the verified import details.

## 与 UniCare Vault 隔离

术语服务使用独立 PostgreSQL 实例或至少独立 PostgreSQL 服务、数据卷、数据库、用户和密码。生产部署不得把 terminology 的 `DATABASE_URL` 指向 Vault 的 `unicarevault` 数据库，也不得复用 `POSTGRES_PASSWORD`。

推荐配置：

```bash
TERMINOLOGY_POSTGRES_HOST=unicare-terminology-pg
TERMINOLOGY_POSTGRES_PORT=5432
TERMINOLOGY_POSTGRES_DB=unicare_terminology
TERMINOLOGY_POSTGRES_USER=unicare_terminology
TERMINOLOGY_POSTGRES_PASSWORD=<独立密钥>
DATABASE_URL=postgresql://unicare_terminology:<独立密钥>@unicare-terminology-pg:5432/unicare_terminology
UNICARE_TERMINOLOGY_URL=http://unicare-terminology:8080
```

Vault 继续使用自己的 `VAULT_POSTGRES_DB` 和 `POSTGRES_PASSWORD`。两套数据库只共享网络，不共享存储、凭据或迁移目录。

### 导入器与 ops 脚本的连接目标

隔离要求同样适用于 `src/unicare_terminology/cli/*` 和 `ops/*.py`。这些脚本一律经
`cli/dsn.py` 解析目标，顺序为：

1. `--dsn`
2. 进程环境的 `TERMINOLOGY_DATABASE_URL` 或 `DATABASE_URL`
3. `--env` 文件里同样这两个键
4. `--env` 文件里的 `TERMINOLOGY_POSTGRES_HOST` / `_PORT` / `_USER` / `_PASSWORD` / `_DB`

共享业务库的 `POSTGRES_*` env 文件**不是回退项**：只带这组键的 env 文件会直接报错并要求显式提供 `TERMINOLOGY_DATABASE_URL` 或 `TERMINOLOGY_POSTGRES_*`。数据库名命中 `TERMINOLOGY_FORBIDDEN_DATABASES` 时拒绝连接。每次连接前向 stderr 打一行 `user@host:port/db`。

容器内执行导入或运维脚本示例：

```bash
docker run --rm --network terminology-net -v "$PWD:/work:ro" \
  -v /mnt/terminology-releases:/releases:ro \
  -v /path/to/terminology.env:/env:ro \
  -w /work -e PYTHONPATH=/work/src unicare-terminology:latest \
  python ops/<script>.py --env /env --dry-run
```

### designation 键的含义

`properties.designation` 只存**与 display 不同**的名称。`pg_fhir.lookup` 序列化时会跳过等于
display 的值，所以存进去只会让 `properties ? 'designation'` 对一个没有可解析同义词的概念为真。
空数组（6a22abb）和等于 display 的值（`ops/drop_redundant_designations.py`，清掉 75,253 行）
都属于这一类。现在 `properties ? 'designation'` 的概念数与"至少有一个不同于 display 的值"的
概念数相等，两者都是 138,251。

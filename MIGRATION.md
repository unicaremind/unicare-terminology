# Vault terminology migration

This repository now owns the terminology assets previously kept in `unicare-vault`:

- governed crosswalks under `src/unicare_terminology/data/`;
- SNOMED drug/formulary exports and high-risk mappings under `data/releases/`;
- release parsers for ICD, SNOMED CT, RxNorm, UMLS and gene terminology under `src/unicare_terminology/importers/`;
- the import CLI under `src/unicare_terminology/cli/import_cli.py`.

The large licensed releases themselves are not copied into Git. Deployments mount them and run the import CLI with an explicit path. The service supports ICD-10/ICD-10-CN, SNOMED CT, LOINC, RxNorm and ATC identifiers; complete coverage is determined by the mounted release files.

## 租户术语统一

生产环境将 `UNICARE_TERMINOLOGY_URL` 指向本服务，并设置 `DATABASE_URL`。首次部署后执行：

```bash
python -m unicare_terminology.cli.seed_globals --dsn "$DATABASE_URL"
```

Vault 的内存后端只用于本地开发和测试；生产环境可设置 `TERMINOLOGY_ALLOW_INMEMORY_FALLBACK=false` 强制禁止回退。

## 迁移验收

在 Vault 工作树执行：

```bash
python -m unicare_terminology.cli.verify_migration /path/to/unicare-vault
```

`ok: true` 表示 Vault 内没有直接依赖旧术语实现；兼容薄层和测试导入不再作为生产依赖。正式数据迁移仍必须使用独立 `TERMINOLOGY_DATABASE_URL` 执行 bootstrap。

### 独立数据库验收

迁移完成后，从目标数据库重新查询并生成独立报告（不会修改迁移原始报告）：

```bash
PYTHONPATH=src python ops/verify_vault_migration.py \
  --dsn "$TERMINOLOGY_DATABASE_URL" \
  --report reports/vault-migration.json \
  --output reports/vault-migration-verification.json
```

该报告包含 `terminology_relationship` 的总数、来源和关系类型分项，资源与映射按 URL 的逐项计数，以及每个来源系统与迁移清单的实际数据库对账。`verification.independent=true` 表示报告来自核验时的目标库查询；只有 `ok=true` 才能作为完整验收证据。

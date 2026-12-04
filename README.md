# unicare-terminology

开源 FHIR R4 医学术语治理与跨标准映射服务，统一管理 CodeSystem、ValueSet、ConceptMap、名称解析与固定版本快照策略（Apache-2.0）。

## 30 秒快速体验（无需数据库）

```bash
pip install -e .
python examples/quickstart.py
```

## 运行在线服务

```bash
pip install -e .
python -m unicare_terminology
```

默认提供在线查询 API：`/lookup/{system}/{code}`、`/conceptmaps/{system}/{code}`、`/resolve?name=...`。生产环境通过 `TERMINOLOGY_CROSSWALK_PATH`（兼容旧变量 `UCV_CROSSWALK_PATH`）注入授权术语数据；开源仓库只包含公开种子数据。

## 术语能力与授权数据边界

本仓库提供 FHIR R4 术语治理服务、跨词表映射注册表、SNOMED/RxNorm/LOINC/ICD/ATC 官方发布导入器与固定版本快照契约。完整的 SNOMED CT、UMLS、RxNorm、LOINC、WHO ICD-11 官方发布文件及商业精校映射属于外部授权数据，**绝不提交 Git**；部署时挂载只读发布目录后使用 `src/unicare_terminology/cli/import_cli.py` 导入。

## 跨服务接入

可使用 `unicare_terminology.client.TerminologyClient` 调用 FHIR 操作和增量接口。设置 `TERMINOLOGY_EVENT_WEBHOOK` 后，资源注册或发布事件会以 JSON POST 到指定地址；生产环境可将 `WebhookPublisher` 替换为 Kafka/RabbitMQ Publisher。

## NATS 发布

生产环境建议使用 NATS JetStream：

```bash
pip install 'unicare-terminology[nats]'
export NATS_URL=nats://nats:4222
```

`NATSPublisher` 使用 `terminology.<resource>.<action>` 主题，并创建 `TERMINOLOGY` JetStream。事件只携带资源 URL 和版本，消费者收到后通过 FHIR API 拉取完整资源；消费者应使用独立的 durable consumer 实现确认和重放。

## NATS 消费端

各服务可使用 `TerminologySync` 在收到 JetStream 事件后按版本拉取 FHIR Bundle：

```python
from unicare_terminology.nats_consumer import TerminologySync
bundle = TerminologySync("http://terminology:8080").fetch_release("2026.09")
```

建议每个下游服务使用独立 durable consumer，事件处理成功后再 ACK。

项目正式名称为 **unicare-terminology**。持久化后端为独立 PostgreSQL + pgvector。数据库结构与导入说明见 [DATABASE.md](DATABASE.md)。

## 独立容器部署

构建并运行术语服务时使用本仓库的 `Dockerfile`：

```bash
docker build -t unicare-terminology:latest .
export TERMINOLOGY_POSTGRES_PASSWORD='<独立密钥>'
export DATABASE_URL="postgresql://unicare_terminology:${TERMINOLOGY_POSTGRES_PASSWORD}@unicare-terminology-pg:5432/unicare_terminology"
docker run --rm --network terminology-net \
  -e DATABASE_URL \
  -e TERMINOLOGY_ALLOW_INMEMORY_FALLBACK=false \
  unicare-terminology:latest \
  python -m unicare_terminology.cli.migrate
```

迁移完成后以同一镜像启动 API。该容器不得注入 Vault 的 `DATABASE_URL`、`POSTGRES_PASSWORD` 或 `VAULT_POSTGRES_DB`。

### 一键初始化独立数据库

```bash
export TERMINOLOGY_DATABASE_URL='postgresql://unicare_terminology:<独立密码>@unicare-terminology-pg:5432/unicare_terminology'
python -m unicare_terminology.cli.bootstrap
python -m unicare_terminology.cli.bootstrap --hl7-path /mnt/releases/hl7_full/site
```

`bootstrap` 只执行 terminology 仓库自己的迁移、全局种子和可选 HL7 导入，不读取 Vault 的数据库变量。

## 与 `unicare-align` 联动

`unicare_terminology.align_adapter.AlignTerminologyAdapter` 实现了 `unicare_align.ports.TerminologyPort`，可零耦合将 FHIR `$lookup` 接入 `unicare-align` 的 OMOP CDM v5.4 转换流程：

```python
from unicare_terminology.align_adapter import AlignTerminologyAdapter, build_omop_concept_map
from unicare_align import fhir_to_omop

adapter = AlignTerminologyAdapter.from_base_url("http://localhost:8080")
concept_map = build_omop_concept_map(
    [("http://hl7.org/fhir/sid/icd-10-cm", "E11.9"), ("http://loinc.org", "4548-4")],
    adapter=adapter,
    default_version="2026.1",
    system_versions={"http://loinc.org": "2.82"},
)
omop = fhir_to_omop(fhir_bundle, concept_map=concept_map)
```

固定术语快照与分组接入见 [契约说明](docs/architecture/PINNED_CODE_RESOLUTION.md)。

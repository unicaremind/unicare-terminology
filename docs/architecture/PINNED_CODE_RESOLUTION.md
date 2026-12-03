# Pinned global CodeSystem resolution

`GET /v1/terminology/codesystem-reference` 要求明确的 `system` 和 `version`，只返回唯一且 active/complete 的 CodeSystem 内容引用。
`POST /v1/terminology/resolve-codes` 消费 portable terminology 1.0 请求并返回固定快照下的编码状态。
两条路径都使用当前已配置后端：PostgreSQL 走精确 system/version/status 查询；开发目录同样精确过滤，不调用公开 seed lookup 兜底。

契约的唯一来源是相邻 `unicare-contracts` 包，运行时副本及 wheel 资源位于 `src/unicare_terminology/contracts/`，摘要记录在 `contracts.lock.json`。

首版仅支持全局完整码表中的精确编码，最多 256 个；不做名称猜测、码表映射或租户 local override。
内嵌子节点参与查询，明确 inactive/deprecated 返回 retired，abstract/notSelectable 返回 not_selectable，不存在返回 unknown。
目录版本不可用、内容不完整、摘要变化、重复节点或不支持的状态语义均失败。

读取沿用现有服务的网络/认证边界；tenant_id 是解析上下文绑定，不是此只读接口签发的授权身份。
响应不是签名凭据。没有修改任何注册、发布或授权策略。

资源摘要覆盖完整 JSON 资源，包含状态与元数据。发布新版本若改变旧资源状态，会使旧快照线上重解析失败。
当前目录并非不可变归档；调用方应保留获准使用的历史解析证据，不能自动降级到最新版本。

参考 OpenCHS `docs/architecture/TERMINOLOGY_BINDING.md` 的 v2 消费流程。

## 独立签名响应

`POST /v1/terminology/resolve-signed-codes` 返回 resolution + attestation，仅对本服务实际解析结果签名。
配置 TERMINOLOGY_SIGNING_KEY_FILE、TERMINOLOGY_SIGNING_KEY_ID、TERMINOLOGY_SIGNING_ENVIRONMENT 和可选 TTL_SECONDS；未配置时 503，原 unsigned API 不受影响。
详见相邻 OpenCHS `docs/architecture/TERMINOLOGY_ATTESTATIONS.md`。公钥由消费方独立配置，响应不提供信任根。

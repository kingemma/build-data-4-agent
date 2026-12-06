# ADR-007：P2 适配器韧性与真实降级

## 背景

M0–M3 的适配器无错误分类、无重试、无并发摄入；Admin API 数据源健康是硬编码 `ok`；压缩器里的 `degraded: false` 是常量，组件故障时没有可审计的降级路径。

## 决策

- 新增 `AdapterError` 三分类：`RetryableAdapterError`、`FatalAdapterError`、`AuthExpiredAdapterError`。
- SDK 层提供 `retry_with_backoff()` 与 `traced_adapter_call()`；只重试 retryable，fatal/auth 立即上抛。
- `GatewayService.ingest()` 基于 `AdapterHealthRegistry` 标记真实健康状态，并新增 `ingest_all()` 使用 `asyncio.gather` 并发摄入。
- `ContextPackage` 增加 `degraded` / `degraded_sources` 字段；上游故障时仍返回已持久化事实，但显式标注降级来源。
- Admin API `/sources/{id}/health` 改为读取真实健康注册表，不再返回硬编码值。

## 备选

- 所有错误统一重试：会放大鉴权失败与不可恢复错误，否决。
- 故障时返回空结果：丢失已有事实，违背业务连续性要求。
- 降级时绕过权限网关：会造成数据越权，严格禁止。

## 后果

- 降级只影响数据新鲜度，不改变 tenant/scope 权限边界；鉴权失败仍直接拒绝。
- 真实组件故障注入目前由测试模拟，未接入 Kafka/VideoPipe 生产健康探针。
- `ContextPackage` 契约升级为向后兼容字段，旧客户端可忽略新增字段。

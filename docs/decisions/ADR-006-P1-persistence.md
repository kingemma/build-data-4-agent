# ADR-006：P1 生产存储与 fail-closed 装配

## 背景

M0–M3 的 event、payload、trace 存储都是进程内字典，重启即丢失；`degraded` 降级与轨迹学习都依赖可持久化的“上次已知事实”。当前环境禁止联网，PRD 指定的 Kafka/MinIO/Qdrant/Graphiti SDK 均未本地安装。

## 决策

- 新增 `RuntimeConfig` 与 `build_runtime_components()`：开发环境使用内存实现；生产环境必须显式配置全部 PRD 组件。
- 生产缺任一配置或缺 `aiokafka` / `minio` / `graphiti_core` 时抛 `ComponentUnavailableError`，启动失败，不静默降级到内存。
- `KafkaEventStore` 用 Kafka 记事件日志、Qdrant REST 做 tenant 隔离检索索引；`MinioPayloadStore` 读取 S3 兼容对象；`PersistentTraceStore` 用可配置 SQLAlchemy URL 持久化轨迹。
- `GatewayService.initialize()` 同时初始化审计表与轨迹存储，夹具引导仅允许写入型 payload store。

## 备选

- 生产继续用内存：重启丢数据，无法满足审计和降级要求。
- 用 Postgres/本地文件替代 PRD 栈：当前用户明确要求严格按 PRD 栈，否决。
- 缺 SDK 时自动回退夹具：会伪装成生产可用，违反 fail-closed 原则。

## 后果

- 本机无法完成 Kafka/MinIO/Qdrant/Graphiti 端到端联调，已在风险清单登记为阻塞。
- 生产适配器代码已就位，但必须在本地 clone + 固定 commit 构建组件后才能真正启用。
- 轨迹存储已可在 SQLite 文件上验证重启持久化，生产 URL 可通过 `PLATFORM_AUDIT_DATABASE_URL` 指定。

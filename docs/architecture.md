# 架构概览

```
L1 分散接入 → 事件归一 → 统一上下文层（语义 / 压缩 / 时间 / 权限）
            → MCP Context Gateway → AI Agent
                    ↓
          Admin API → Vue 前端（只读管理页）
```

## 核心边界

- Agent 只调用 `core/context_gateway` 暴露的 7 个 MCP 工具，禁止通用执行能力。
- 连接器集成开源组件；自建只做语义层、压缩层、权限网关与治理闭环。
- `event_time` 为事实发生时间，`ingest_time` 为系统获知时间；检索默认前者。
- 每条 fact 必须带 `provenance` 与 `valid_from/valid_to`。
- 外部返回文本统一标记为不可信；越权必须拒绝并写审计。

## 模块

| 目录 | 职责 |
|---|---|
| `contracts/` | JSON Schema 与 MCP 工具白名单 |
| `semantics/` | 声明式实体、指标、字段映射、轨迹过滤策略 |
| `core/adapter_sdk/` | 统一适配器协议 |
| `core/normalization/` | 事件归一、契约校验、事件存储 |
| `core/semantic_layer/` | 本体与版本化、确定性语义编译器、参数化 AST、受控聚合、指标视图/维度、计划回放、字段血缘 |
| `core/compression/` | 时序 / 视频 / CUA 压缩器 |
| `core/retrieval/` | 混合检索（keyword + vector + rerank）、embedding/rerank provider、租户+ACL 预过滤向量索引（SQLite） |
| `core/quality/` | 质量规则（5 类）、字段剖析与漂移（5 种方法）、告警/阻断、质量 fact 与确定性治理 Agent（SQLite 持久化） |
| `core/pipeline/` | 连接器框架（volume/file/http）、声明式 ODS/DWD/DWS/DIM/ADS 分层管线、expectations、DAG 调度器与 CI/CD Bundle（SQLite 持久化与 YAML 声明） |
| `core/agents/` | 声明式子 Agent 与流水线、workspace_rule、Owner 审核、四层记忆（L1/L2/L3/L4）、HITL 动作（YAML 声明 + SQLite 持久化） |
| `core/security/` | 三要素熔断（SQLite 持久化）、双引擎注入检测、AST LIMIT 护栏、安全运行时服务（`config/security.yaml`） |
| `core/bi/` | BI 问数/下钻与仪表盘（SQLite `bi.db` 按租户持久化，复用语义查询与计划回放） |
| `core/catalog/` | 资产目录与 Volume 文件目录（manifest + blob 持久化） |
| `core/temporal_memory/` | bi-temporal 协议、Graphiti 与内存后端 |
| `core/context_gateway/` | FastMCP server、权限网关、审计 |
| `core/governance/` | 注入防护、轨迹回流、评测指标 |
| `core/admin_api/` | FastAPI `/api/v1` |
| `adapters/` | 五个源适配器 + `volume_media`（Volume 文件接入，按 JSON/JSONL 转事件） |
| `web/` | Vue 3 管理前端（`/bi` 为 BI 问数与看板） |
| `web/nginx.conf`、`infra/docker-compose.yml`、`infra/otel-config.yaml`、`infra/tempo-config.yaml` | 生产容器编排：admin-api/web/otel-collector 默认启动，`production` profile 提供 kafka/minio/qdrant/graphiti/falkordb/tempo；OTLP gRPC → collector → Tempo |
| `third_party/` | 本地 clone 组件与 MANIFEST |

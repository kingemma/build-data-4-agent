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
| `core/semantic_layer/` | 指标解析、受控聚合、字段血缘 |
| `core/compression/` | 时序 / 视频 / CUA 压缩器 |
| `core/temporal_memory/` | bi-temporal 协议、Graphiti 与内存后端 |
| `core/context_gateway/` | FastMCP server、权限网关、审计 |
| `core/governance/` | 注入防护、轨迹回流、评测指标 |
| `core/admin_api/` | FastAPI `/api/v1` |
| `adapters/` | 五个源适配器（当前为离线夹具） |
| `web/` | Vue 3 管理前端 |
| `third_party/` | 本地 clone 组件与 MANIFEST |

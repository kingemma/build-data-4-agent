# ADR-001: M0 采用内存事件存储与静态身份，权限边界置于 Gateway

- 状态：已采纳（M0）
- 日期：2026-12-02

## 背景

PRD §2 要求连接器集成开源、统一上下文层自建；§8 要求权限边界自主可控；
§14 要求先冻结契约再搭 M0 骨架。M0 需要在没有 Kafka / Airbyte / IdP 的环境里
跑通可验证闭环，同时不能把"只读取数"误当成权限边界。

## 决策

1. 先冻结 `contracts/` 四个文件（三个 JSON Schema + `mcp_tools.yaml`），
   所有模块只依赖契约，不依赖具体实现。
2. M0 事件存储用 `InMemoryEventStore`，业务源用 `FixtureBusinessSystemAdapter`
   读离线夹具；两者都实现 PRD 定义的协议，后续替换 Kafka / Airbyte 不动上游代码。
3. 权限网关自建，Agent 只持有 opaque token，scope 由 `IdentityProvider` 映射，
   工具白名单直接读取 `mcp_tools.yaml`；tenant 是所有存储查询的必填参数。
4. 每次 MCP 调用强制：解析身份 → scope 校验 → OTel span → 带 provenance 返回 → 审计落库；
   拒绝也写审计。
5. M2 工具（`describe_video`、`replay_trajectory`）只注册不伪造数据，
   调用时返回明确的 `CAPABILITY_UNAVAILABLE`。

## 备选

- 直接接 Airbyte + Kafka：M0 阶段依赖过多，无法快速验证权限与血缘链路。
- 用官方 Postgres MCP：PRD §8.1 指出其"只读事务"可绕过，不能作为权限边界。
- 把 scope 直接作为工具参数交给 Agent：Agent 可自行提权，违反 C5。

## 后果

- 正面：M0 可在纯 Python 环境跑通全部 DoD；权限与血缘逻辑后续无需重写。
- 负面：事件重启后丢失、身份为静态映射、语义检索为关键词匹配，
  均需在 M1/M3 替换为 Kafka、可信 IdP 与向量检索。
- 风险：生产部署前必须完成 PRD §12 的 R1–R6 验证。

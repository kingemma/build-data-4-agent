# ADR-004: M3 全栈加固——注入防护、轨迹回流、Admin API 与离线交付

- 状态：已采纳（M3）
- 日期：2026-12-04

## 背景

PRD §8.2 要求对外部文本做注入检测与隔离；§9.2 要求 Agent 调用轨迹回流到
Graphiti 并影响后续召回；§4.4 要求 Admin API 与 MCP 共享权限网关和语义层；
§10 新增 Vue 前端五页；§11 要求所有开源组件本地 clone、固定 commit、断网构建。

## 决策

1. 外部文本统一经 `InjectionGuard`：正则检测指令性内容，命中则加
   `[不可信数据·已降权]` 前缀，并在 OTel span 与轨迹中记录原因。
   红队用例集 8 条纳入 `evaluations/datasets/red_team_cases.json`。
2. 每次 MCP 工具调用生成 `AgentTrace`（身份/工具/参数/fact_id/后续行为/评价），
   写入 bi-temporal 记忆；`search_context` 按历史评价分数对 fact 重排，
   不新增 MCP 工具，保持七工具白名单。
3. Admin API 用 FastAPI `/api/v1`，通过共享的 `PermissionGateway` 鉴权；
   前端只经 Admin API 取数，不直连 MCP、数据库或对象存储。
4. OTel span 从 MCP 层延伸到语义层（`semantic.resolve`）与存储层
   （`storage.event_store.search`），形成全链路追踪。
5. `third_party/MANIFEST.yaml` 升级为 §11 的 `projects:` 结构；
   提供 `clone/build/verify/dev_up` 四个幂等脚本，`docker-compose.yml`
   中所有服务均带本地 `build:` 字段。
6. 前端 `web/` 使用 Vue 3 + TypeScript + Vite + Pinia + Vue Router +
   Element Plus + ECharts，评测看板展示 §9.3 五项指标。

## 备选

- 把注入检测放在 Agent 侧：不可控，且 MCP Gateway 是唯一入口。
- 为轨迹回流新增 MCP 工具：会破坏已冻结的七工具白名单。
- Admin API 另建权限逻辑：违反 §4.4"不允许出现两套逻辑"。
- 前端直接调用 MCP Gateway：违反 §10.2 职责边界。

## 后果

- 正面：M3 六项 DoD 可重复验证；47 测试与四个里程碑执行器全绿。
- 负面：正则注入检测有误报/漏报风险，需持续扩充红队集；
  轨迹重排只影响顺序，不改变过滤条件。
- 风险：FastMCP / Graphiti 仍为公网 pip 安装（MANIFEST 标记 NONCOMPLIANT）；
  VideoPipe、Kafka、MinIO、Qdrant、OTel Collector 未本地构建；
  完全断网运行尚未在隔离网络命名空间验证。

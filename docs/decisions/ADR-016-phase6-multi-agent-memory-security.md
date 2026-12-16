# ADR-016 阶段 6：多 Agent、workspace_rule、Owner 审核、四层记忆与安全加固

## 背景

阶段 5 完成了连接器、声明式分层管线与 DAG/Bundle，但平台仍缺少受控的 Agent 协作层：没有声明式子 Agent 与流水线、没有工作区规则注入、没有配置/高风险动作的人工审批、没有分层记忆与跨工作区共享机制，也缺少三要素熔断、双引擎注入检测、AST LIMIT 护栏与 HITL 等安全加固。

## 决策

1. **声明式 Agent 与流水线（`config/agents.yaml`）**：`AgentDefinition` 校验 `allowed_tools` 必须非空且为冻结白名单（7 个 MCP 工具）的子集，scopes 仅允许只读数据 scope（拒绝 `admin:*` 与非 `:read`）；`AgentPipelineDefinition` 声明有序步骤（唯一 `step_id`），步骤引用的 Agent 必须存在且工具 ⊆ 该 Agent 的 `allowed_tools`；`AgentDocument` 保证 Agent/流水线 ID 唯一。`AgentStore` 原子写回 YAML（临时文件 + `os.replace`），更新递增 `revision`，被流水线引用的 Agent 禁止删除（`AGENT_IN_USE`→409）；文件缺失或非法 fail-closed（`ContractViolationError`）。路径由 `PLATFORM_AGENTS_PATH` 覆盖，默认 `config/agents.yaml`。
2. **workspace_rule 声明式注入**：`config/workspace_rules.yaml` 声明工作区规则（`rule_id`、`workspace` 或通配 `*`、priority 0..1000、enabled、version/revision），`WorkspaceRuleStore` 原子写回并递增 version/revision；路径由 `PLATFORM_WORKSPACE_RULES_PATH` 覆盖。Agent 运行时只加载 enabled 且匹配当前工作区或 `*` 的规则，按优先级降序写入运行输出与 `workspace_rule_ids`。
3. **受控子 Agent 执行与流水线**：`core/agents/service.py` 的 `AgentService.run_agent` 为每一步签发 `agent:<agent_id>` 身份令牌（只带该 Agent 声明的 scopes），经 `GatewayService` 调用白名单工具；步骤校验工具在 `allowed_tools` 与 scope 满足，失败记录 `TOOL_NOT_ALLOWED`/`PERMISSION_DENIED` 并计入熔断；`run_pipeline` 顺序执行步骤，缺省工具为 `search_context` 或首个允许工具，支持 `{var}` 模板与 `steps.<step_id>`/`fact_id` 自动串联，任一步失败则后续标记 `SKIPPED`。运行记录持久化于 `PLATFORM_DATA_DIR/agents.db`（SQLite：`agent_runs`/`agent_pipeline_runs`/`approvals`/`memory_entries`），审计 `agent_run`/`agent_tool`/`agent_pipeline_run`。
4. **Owner 审核闭环**：Owner（subject `owner`）调用声明变更直接生效；其他调用者创建 `pending` 的 `ApprovalRequest`（`apr-*`，审计 `approval_request`）。`approve`/`reject` 校验调用者为审批 owner 或 `owner` 且不得自审批（`PermissionDeniedError`）；决策通过 SQLite 条件 UPDATE 原子抢占（重复决策 `APPROVAL_CONFLICT`→409），通过后应用配置变更（agent/流水线/规则 upsert/delete、`memory_share`）并标记 `applied` 与结果，拒绝不落盘。审计 `approval_approve`/`approval_reject`。
5. **四层记忆**：`core/agents/memory.py` 提供 L1 工作记忆（必须 `session_id`，默认 TTL 1h）、L2 情景记忆（按工作区，默认 TTL 24h，Agent/流水线运行摘要写入）、L3 长期结构化记忆（必须 `key`，按 key 版本化：新版本关闭旧版本 `valid_to`、`version+1`、`supersedes` 指向旧条目，支持 `as_of` 历史回溯，保留历史版本）、L4 共享知识（只能经 `propose_memory_share` → Owner 审批写入，仅源工作区、显式 `shared_workspaces` 或 `*` 可见）。所有读写/删除/清理按 `tenant + workspace` 隔离并写审计（`memory_write`/`memory_delete`/`memory_evict`/`memory_share`）；过期条目可搜索过滤或 `evict_expired` 清理；`GET /api/v1/memory/layers` 返回层级元数据与计数。
6. **HITL 高风险动作**：`config/security.yaml` 的 `hitl.require_approval_actions` 配置需审批动作；非 Owner 调用 `execute_action`（`pipeline_run`/`quality_rule_upsert`）且缺 `approval_id` 时创建 `action` 类型审批申请并抛 `ApprovalRequiredError`（409 detail 含申请 ID）；Owner 通过后携带 `approval_id` 仅可执行一次（再次执行 `APPROVAL_CONFLICT`），Owner 可直接执行；未知动作 `HITL_ACTION_UNKNOWN`。审计 `hitl_action`。
7. **三要素熔断**：`core/security/store.py` 的 `SecurityRuntimeStore`（`PLATFORM_DATA_DIR/security.db`）persist `circuit_events`/`circuit_resets`；`ThreeFactorCircuitBreaker` 以 `(tenant, workspace)` 为 scope，在 `window_minutes` 窗口内按 `security.yaml` 阈值统计 `permission_denied`（默认 3）、`injection`（默认 1）、`budget_exceeded`（默认 2），超阈值打开熔断（后续运行被 `CIRCUIT_OPEN` 拒绝）；Owner 重置记录 reset 时间戳并写审计 `security_circuit_reset`，窗口过期事件不再计数。
8. **双引擎注入检测、AST LIMIT 护栏与错误映射**：`DualEngineGuard` 规则引擎（pattern reasons）+ 结构化引擎（role marker/chat template/policy override 等）独立判定并支持嵌套扫描；`GatewayService` 对参数摘要与工具结果做双引擎扫描，命中且 `block_on_detection=true` 时拒绝并抛 `InjectionBlockedError`（审计 deny），Agent 步骤同时记录 injection 事件触发熔断。`core/security/ast.py` 的 `enforce_ast_limits` 要求唯一末位 LIMIT 且不超过 `max_limit`（默认 1000），并限制 join/filter/节点总数，语义编译器与受控执行器强制接入。`core/errors.py` 新增 `CircuitOpenError`/`ToolNotAllowedError`/`InjectionBlockedError`/`ApprovalRequiredError`，Admin API 统一映射为 403/409。
9. **Admin API 与前端**：Admin 新增 `/api/v1/security/*`（status/config/inspect/circuit/circuit reset/actions execute）、`/api/v1/agents*`、`/api/v1/agent-pipelines*`、`/api/v1/workspace-rules*`、`/api/v1/approvals*`、`/api/v1/memory*`（写操作 `admin:write`，读 `admin:read`；Owner 专属操作如熔断重置对非 Owner 返回 403）。前端新增 `/agents` 页面（智能体与运行 / 工作区规则 / Owner 审批与 HITL / 四层记忆 / 安全加固 五标签）与菜单项，仅调用 `/api/v1`。MCP 工具白名单保持冻结的 7 个工具，内部能力不走 MCP。
10. **环境变量**：新增 `PLATFORM_SECURITY_PATH`、`PLATFORM_AGENTS_PATH`、`PLATFORM_WORKSPACE_RULES_PATH`，登记于 `core/infra/env_keys.py` 与 `infra/.env.example`；新增 `config/security.yaml`、`config/agents.yaml`、`config/workspace_rules.yaml` 声明式默认配置。

## 备选方案

- 允许 Agent 声明 `admin:*` 或任意工具：会突破 MCP 白名单与 RBAC；改为模型校验阶段拒绝。
- 审批由调用方直接执行而非 Owner 决策：无法满足 HITL；改为持久化审批 + 原子条件抢占，重复决策冲突。
- L4 共享记忆直接写入：无法保证跨工作区隔离；改为只能经 Owner 审批的 `memory_share` 流程。
- 熔断状态放内存：进程重启丢失；改为 SQLite 持久化事件与重置记录。
- 双引擎只保留正则：无法识别结构化角色/模板注入；改为规则 + 结构化引擎独立判定并合并原因。

## 后果

- Admin 写接口会真实写回 `config/agents.yaml`、`config/workspace_rules.yaml`，测试与评测必须隔离 `PLATFORM_AGENTS_PATH`、`PLATFORM_WORKSPACE_RULES_PATH`、`PLATFORM_SECURITY_PATH` 与 `PLATFORM_DATA_DIR`。
- `agents.db`/`security.db` 为开发/评测默认 SQLite 持久化；生产部署需挂载持久卷并纳入备份。
- Agent 仅能通过已声明 scope 的本地令牌访问网关；不提供通用执行/任意工具注册能力。
- 后续阶段 7（BI 问数与钻取）应复用 `AgentService`/`MemoryService`/Admin API，不另起执行或记忆逻辑。

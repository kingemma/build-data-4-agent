# 运行手册

## 日常开发

```bash
uv sync
uv run pytest -q
uv run python evaluations/runners/check_m0.py
uv run python evaluations/runners/check_m1.py
uv run python evaluations/runners/check_m2.py
uv run python evaluations/runners/check_m3.py
```

前端：

```bash
cd web
pnpm install --offline
pnpm dev
```

Admin API：

```bash
uv run uvicorn core.admin_api.app:app --port 8000
```

## 配置

所有配置项（后端、前端构建期、compose 编排）统一在 `infra/.env.example` 声明；代码通过 `core/infra/env_keys.py` 的常量引用，禁止散落字符串字面量。部署时复制为 `infra/.env`（已被 Git 忽略），`docker compose --project-directory infra` 会自动加载；前端 VITE_ 变量经 compose build args 在构建期注入。`tests/test_env_contract.py` 会校验三者不漂移。

## 数据治理（阶段 1）

统一资产目录、数据源注册表、解析血缘与数据策略都跟随 `PLATFORM_DATA_DIR`；未配置时开发态默认落到 `.runtime/data`，事件、payload、轨迹、审计、资产目录、数据源与解析血缘均为文件持久化（重启不丢）。开发态 `.runtime/data` 为本地运行目录，已被 Git 忽略；测试通过 `tests/conftest.py` 为每个用例注入独立 `PLATFORM_DATA_DIR`。资产目录通过 `POST/GET /api/v1/assets` 注册/查询，支持 `table`、`volume`、`model`、`external` 四类资产与 `catalog.schema.asset` 三级命名空间。未登记资产默认拒绝（`can_read_asset` fail-closed）；`semantics/mappings.yaml` 的 `asset_ref` 把指标字段映射到资产，运行时须先在资产目录登记，夹具引导（`bootstrap_gateway`）会按夹具 tenant 自动登记映射引用的资产，`explain_provenance` 会展开 `field_mapping → asset → column`，语义页血缘抽屉也会展示资产与 `asset_ref.source_field` 列血缘。

命名空间级默认 scope 通过 `GET /api/v1/asset-namespaces/scopes` 与 `PUT /api/v1/asset-namespaces/scopes/{namespace}` 管理（`catalog` 或 `catalog.schema`），资产未显式配置 scope 时逐层继承；前端资产页提供“命名空间 ACL”对话框。`external` 资产为免 ETL 镜像源：登记后 `mirror_status=pending`，通过 `POST /api/v1/assets/{full_name}/sync` 校验 `source_ref` 已在数据源注册表登记且健康后更新为 `mirrored` 并记录 `mirrored_at`，源不存在或 `down` 时返回 409 并持久化 `failed`；前端资产页显示镜像状态并提供“同步镜像”。

数据源注册表持久化到 `PLATFORM_DATA_DIR/sources.json`，通过 `GET/POST/PATCH/DELETE /api/v1/sources` 管理并严格按 tenant 隔离；`reconnect` 会结合适配器健康快照更新持久化 health。

权限策略定义来自版本化文件 `config/policies.yaml`（`scope → 可见视图`），文件缺失时 fail-closed，不再在代码里内置默认策略；`PATCH /api/v1/policies` 才写回同一文件。

行/列/标签策略默认定义在版本化文件 `config/data_policies.yaml`（缺失时 fail-closed），可通过 `GET/PATCH /api/v1/data-policies` 读取与整体替换；前端策略页的“运行时数据策略”为结构化表单（按 scope 编辑行规则、列规则与标签规则），不再直接编辑裸 JSON：

```yaml
version: "1.0.0"
policies:
  sales:read:
    rows:
      - field: region
        allowed_values: [华东区]
    columns:
      analytics.sales.orders:
        deny: [amount]
        mask: [customer_email]
    deny_tags: [pii]
    require_tags: [approved]
```

`rows` 为白名单过滤，payload 缺失字段或无法读取时拒绝；`columns.deny` 直接拒绝事实/查询，`columns.mask` 在读取 payload 时替换为 `***`；`deny_tags` / `require_tags` 是基于资产 `tags` 的 ABAC 规则（命中 deny 或未满足 require 即拒绝）。策略每次调用都重新读取，Admin PATCH 后即时生效。OBO 令牌签发入口 `POST /api/v1/auth/obo` 在策略页“OBO 签发”标签页提供表单（被代理人 subject + 收窄后的 scopes，返回 token 与 effective_scopes）。

Phase 1 能力评测集位于 `evaluations/datasets/phase1_cases.json`，由 `evaluations/runners/check_phase1.py` 读取执行（覆盖目录 ACL/未登记拒绝、标签 ABAC、列级血缘落盘重启还原、Tracing v2 plan/result/root_cause 与 v2 轨迹回流），已纳入 `scripts/verify_offline.sh` 第 4 步。

OBO 由可信身份层在 token 中注入 `obo_sub`、`obo_tenant`、`obo_scope`，Agent 可见工具参数不暴露这些字段。权限网关要求被代理人与调用方 tenant 一致，并把调用方 scope 与被代理人 scope 求交集后作为有效权限。

Agentic Tracing v2 使用独立契约 `contracts/agent_trace_v2.schema.json`（`urn:schema:agent_trace:v2`），不修改冻结的 v1 契约。每次 MCP 工具调用都会记录 OTel `session_id/span_id/parent_span_id`、step 序号、有效 scopes、OBO 主体、策略决策、资产与列血缘，以及 `plan`（意图/工具/参数）、`result`（状态/事实数/资产数/列数/注入标记）与 `root_cause`（拒绝原因或注入原因）；管理面通过 `GET /api/v1/traces/v2` 读取并在轨迹详情中展示。v2 轨迹使用独立的 `agent_traces_v2` 表，生产环境跟随审计库持久化、开发态落入 `PLATFORM_DATA_DIR/audit.db`，v1 轨迹接口保持不变。

## 第三方组件

```bash
bash scripts/clone_third_party.sh
bash scripts/build_third_party.sh
bash scripts/verify_offline.sh
bash scripts/dev_up.sh
```

- 首次 clone 需联网并固定 commit；之后构建与评测必须断网。
- 禁止直接修改 `third_party/` 内源码；补丁放 `third_party/patches/`。
- 版本升级：改 MANIFEST commit → 重跑 clone/build → 全部评测 → 写 ADR。

## 生产存储

生产启动必须显式配置 PRD 组件；任一缺失会 fail-closed，不会退回内存实现：

```bash
PLATFORM_AUDIT_DATABASE_URL=sqlite+aiosqlite:///var/lib/platform/audit.db
PLATFORM_KAFKA_BOOTSTRAP=127.0.0.1:9092
PLATFORM_KAFKA_TOPIC=domain.events
PLATFORM_MINIO_ENDPOINT=127.0.0.1:9000
PLATFORM_MINIO_ACCESS_KEY=minio
PLATFORM_MINIO_SECRET_KEY=<secret>
PLATFORM_QDRANT_URL=http://127.0.0.1:6333
PLATFORM_GRAPHITI_URL=http://127.0.0.1:8001
OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4317
```

需本地安装 `aiokafka`、`minio`、`graphiti-core` 后才能进入生产模式。

## 身份与认证

平台同时支持用户名密码与 OIDC 登录，两种登录最终都返回 Bearer token 并复用同一 RBAC。

生产环境必须配置：

```bash
PLATFORM_ENV=production
PLATFORM_OIDC_ISSUER=https://idp.example.com
PLATFORM_OIDC_AUDIENCE=domain-platform
PLATFORM_OIDC_JWKS_URL=https://idp.example.com/.well-known/jwks.json
PLATFORM_OIDC_TENANT_CLAIM=tenant
PLATFORM_OIDC_SCOPE_CLAIM=scope
PLATFORM_USER_STORE=/etc/platform/users.json
PLATFORM_PASSWORD_JWT_SECRET=<至少 32 字节随机密钥>
PLATFORM_LOCAL_TOKEN_ISSUER=domain-platform
PLATFORM_LOCAL_TOKEN_AUDIENCE=domain-platform-web
```

本地用户库只保存 PBKDF2 摘要，示例结构见 `config/users.json`。开发/评测账号：

| 用户名 | 密码 | scopes |
|---|---|---|
| `admin` | `admin123` | admin:read, admin:write |
| `analyst` | `analyst123` | sales:read, timeseries:read |

用户名密码登录：

```bash
curl -X POST http://127.0.0.1:8000/api/v1/auth/password \
  -H "Content-Type: application/json" \
  -d '{"username":"admin","password":"admin123"}'
```

Admin API 使用标准 Bearer 令牌：

```bash
curl -H "Authorization: Bearer <access_token>" http://127.0.0.1:8000/api/v1/evaluations
```

OIDC 授权码 + PKCE 需配置：

```bash
VITE_OIDC_AUTHORITY=https://idp.example.com
VITE_OIDC_CLIENT_ID=domain-platform-web
VITE_OIDC_AUDIENCE=domain-platform
```

`X-Auth-Token` 仅用于本地兼容，不得进入生产调用。

开发/评测静态令牌（仅限 `PLATFORM_ENV != production`）：

| 令牌 | 身份 | scopes |
|---|---|---|
| `token-sales-read` | agent-sales | sales:read, timeseries:read |
| `token-no-scope` | agent-restricted | profile:read |
| `token-beta` | agent-beta | sales:read |
| `token-all-scopes` | agent-eval | 全部读 scope |
| `token-admin` | admin | admin:read, admin:write |

## MCP Gateway 启动

```bash
PLATFORM_MCP_AUTH_TOKEN=token-sales-read \
  uv run python -m core.context_gateway --transport stdio

uv run python -m core.context_gateway --transport sse --host 127.0.0.1 --port 8765
```

SSE 客户端必须发送 `Authorization: Bearer <access_token>`；stdio 令牌只能来自启动环境。

## 启动制品校验

生产启动会读取 `third_party/MANIFEST.yaml`，拒绝 `pending`、`registered_only`、`NONCOMPLIANT` 组件，并校验已 clone 项目 HEAD 与固定 commit 一致。离线检查可运行：

```bash
bash scripts/verify_offline.sh
```

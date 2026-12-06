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

# build-data-4-agent

领域数据工程化平台：把时序数据、视频流、Computer use 轨迹、业务系统与 API 数据
统一转换为"可信上下文"，通过 MCP Context Gateway 供 AI Agent 消费。

完整技术方案见 [`领域数据工程化平台.md`](领域数据工程化平台.md)。

## 当前状态：M0 + M1 + M2 + M3 已完成

### M0 最小闭环

- [x] `contracts/` 四个契约文件已冻结（`unified_event` / `context_package` /
  `compressed_segment` / `mcp_tools.yaml`）
- [x] 适配器 SDK + 事件归一（双时间轴强制校验）
- [x] MCP Context Gateway：7 个白名单工具，无 `execute_sql`
- [x] 权限网关：opaque token → scope 映射、tenant 强制隔离、拒绝留审计
- [x] OTel span + 结构化审计日志
- [x] 契约运行时校验（jsonschema）

### M1 语义 + 时序

- [x] `semantics/*.yaml`：2 类实体 + 5 个核心指标 + 字段映射，全部纳入 Git
- [x] 自然语言 → 指标 URN → 真实数值聚合 → 带字段血缘的 fact
- [x] 时序压缩器：10080 点压到 ≤400 tokens，异常段保留原始精度
- [x] `explain_provenance` 展开到源字段
- [x] bi-temporal 协议 + Graphiti 生产适配器 + 内存测试后端

### M2 视频 + CUA

- [x] `third_party/` 本地 clone 登记（vus / OpenCUA 固定 commit，VideoPipe 仅登记）
- [x] §7.4 异步 `Compressor` 协议
- [x] 视频压缩器：30 分钟 → ≤30 代表帧 + 对齐字幕 + token 估算，关键事件保留
- [x] CUA 压缩器：动作归约 + 状态-动作匹配 + 版本化过滤策略
- [x] `describe_video` / `replay_trajectory` 真实实现，支持任意 step 范围

### M3 生产加固与闭环

- [x] Prompt injection 防护 + 8 条红队用例
- [x] 调用轨迹回流 bi-temporal 记忆，并影响后续召回排序
- [x] FastAPI Admin API `/api/v1`（与 MCP 共享权限网关和语义层）
- [x] 五项评测指标 + Vue 评测看板
- [x] OTel 覆盖 MCP → 语义层 → 存储全链路
- [x] MANIFEST v2 + 四个离线脚本 + 本地 build 镜像配置

## 快速开始

```bash
# 本地debug
.venv/Scripts/python.exe .runtime/start_server.py
pnpm --dir web dev --host 127.0.0.1 --port 5174 --strictPort


```

```bash
uv sync
uv run pytest -v
uv run python evaluations/runners/check_m0.py
uv run python evaluations/runners/check_m1.py
uv run python evaluations/runners/check_m2.py
uv run python evaluations/runners/check_m3.py

# 本地组件与离线交付
bash scripts/clone_third_party.sh
bash scripts/build_third_party.sh
bash scripts/verify_offline.sh
bash scripts/dev_up.sh
```

## 接入 LoginOne OIDC 登录

平台支持两种登录方式：本地用户名密码与外部 OIDC（当前已对接 LoginOne 统一身份认证平台）。
OIDC 登录采用标准**授权码 + PKCE（S256）**，平台后端只信任 IdP 签发的 JWT，不接触用户密码；
登录成功后使用 LoginOne 的 `access_token` 作为平台 Bearer 令牌，经统一权限网关映射为平台
`Identity`（`sub` / `tenant` / `scope`），与本地密码登录复用同一 RBAC 与租户隔离。

### 1. 运行前提

| 组件 | 默认地址 | 说明 |
|---|---|---|
| LoginOne 后端（OIDC Provider） | `http://localhost:3000` | 需已启动，提供 `/auth`、`/token`、`/.well-known/jwks.json`、`/end_session` |
| LoginOne 前端登录门户 | `http://localhost:5173` | 登录页、授权同意页 `/consent` |
| 平台 Admin API | `http://127.0.0.1:8000` | 加载 `infra/.env` 中的 `PLATFORM_OIDC_*` |
| 平台前端 dev | `http://127.0.0.1:5174` | 加载 `web/.env.local` 中的 `VITE_OIDC_*` |

LoginOne 启动示例（独立仓库，使用其已配置的 PostgreSQL + Redis）：

```bash
# LoginOne 后端：读取 backend/.env，监听 3000
cd backend && npm start
# LoginOne 前端：监听 5173
cd frontend && npm run dev
```

LoginOne 开发/种子管理员账号为 `admin / admin123`（以 LoginOne 的 `backend/.env` 与 seed 为准）。

### 2. 在 LoginOne 注册平台 OIDC 客户端

平台在登录时使用的是**公开客户端 + PKCE**，浏览器端不保存 `client_secret`。
在 LoginOne 管理后台（`http://localhost:5173/admin/clients`）新建客户端，或通过管理 API 创建：

```bash
# 1) 登录 LoginOne 管理员，保存会话 Cookie
curl -c loginone.cookies -X POST http://localhost:3000/api/auth/password \
  -H "Content-Type: application/json" \
  -d '{"username":"admin","password":"admin123"}'

# 2) 创建 OIDC 客户端（记录返回的 client_id）
curl -b loginone.cookies -X POST http://localhost:3000/api/clients \
  -H "Content-Type: application/json" \
  -d '{
    "client_name": "领域数据工程化平台",
    "description": "build-data-4-agent 平台 Web 管理端 OIDC 登录",
    "redirect_uris": [
      "http://localhost:5174/oidc/callback",
      "http://127.0.0.1:5174/oidc/callback",
      "http://localhost:5175/oidc/callback",
      "http://127.0.0.1:5175/oidc/callback",
      "http://localhost:5173/oidc/callback",
      "http://127.0.0.1:5173/oidc/callback",
      "http://localhost:8080/oidc/callback",
      "http://127.0.0.1:8080/oidc/callback"
    ],
    "post_logout_redirect_uris": [
      "http://localhost:5174/login",
      "http://127.0.0.1:5174/login",
      "http://localhost:5175/login",
      "http://127.0.0.1:5175/login"
    ],
    "scope": "openid profile email admin:read admin:write sales:read timeseries:read",
    "grant_types": ["authorization_code"],
    "response_types": ["code"]
  }'
```

要点：

- `redirect_uris` 必须与浏览器实际访问平台时的 `origin + "/oidc/callback"` **精确匹配**（协议、主机、端口都要一致）。
  `localhost` 与 `127.0.0.1` 在 LoginOne 中视为不同地址，需要分别登记。
- `post_logout_redirect_uris` 用于退出后回到平台登录页，可登记平台各 dev 端口的 `/login`。
- `scope` 与平台申请及 RBAC 所需 scope 对齐；LoginOne 会把授权请求中的 `scope` 原样签入 `access_token`。
- 后续调整白名单可通过管理后台或 `PUT /api/clients/<client_id>` 更新，避免出现 `invalid_redirect_uri`。

### 3. 配置平台后端环境变量

在 `infra/.env`（已被 `.gitignore` 忽略，不入库）中配置：

```bash
PLATFORM_OIDC_ISSUER=http://localhost:3000
PLATFORM_OIDC_AUDIENCE=<LoginOne 返回的 client_id>
PLATFORM_OIDC_JWKS_URL=http://localhost:3000/.well-known/jwks.json
PLATFORM_OIDC_ALGORITHMS=RS256
PLATFORM_OIDC_TENANT_CLAIM=tenant
PLATFORM_OIDC_DEFAULT_TENANT=acme
```

变量含义与适配原因：

- `PLATFORM_OIDC_ISSUER` 必须等于 LoginOne 的 `ISSUER`（`http://localhost:3000`），JWT 校验会严格比对 `iss`。
- `PLATFORM_OIDC_AUDIENCE` 必须等于 LoginOne 客户端 ID；LoginOne 签发的 `access_token.aud` 为 `client_id`。
- `PLATFORM_OIDC_JWKS_URL` 指向 LoginOne 的 `/…/.well-known/jwks.json`，平台用其公钥验签 RS256 令牌。
- `PLATFORM_OIDC_TENANT_CLAIM=tenant`：优先读取令牌中的 `tenant`（或回退 `tid`）claim。
- `PLATFORM_OIDC_DEFAULT_TENANT=acme`：LoginOne 的 `access_token` 只包含
  `sub / scope / aud / iss / iat / exp / jti`，没有 `tenant`/`tid` claim；此项用于缺省映射平台租户。
  留空时仍按 fail-closed 拒绝缺少 tenant 的令牌，生产必须显式设置。

该变量同时已登记在 `core/infra/env_keys.py` 与 `infra/.env.example`，并由
`infra/docker-compose.yml` 的 `admin-api` 透传；生产部署可用 `infra/.env` 注入。

### 4. 配置平台前端构建期变量

在 `web/.env.local`（已被 `.gitignore` 忽略，不入库）中配置 Vite 变量：

```bash
VITE_OIDC_AUTHORITY=http://localhost:3000
VITE_OIDC_CLIENT_ID=<LoginOne 返回的 client_id>
VITE_OIDC_AUDIENCE=<LoginOne 返回的 client_id>
VITE_OIDC_SCOPE=openid profile email admin:read admin:write sales:read timeseries:read
VITE_OIDC_REDIRECT_URI=
VITE_OIDC_AUTHORIZE_URL=http://localhost:3000/auth
VITE_OIDC_TOKEN_URL=http://localhost:3000/token
```

要点：

- LoginOne 的授权端点是 `/auth`、令牌端点是 `/token`，与平台默认的 `/authorize`、`/oauth/token` 不同，
  因此必须显式配置 `VITE_OIDC_AUTHORIZE_URL` 与 `VITE_OIDC_TOKEN_URL`。
- `VITE_OIDC_REDIRECT_URI` 留空时前端自动使用 `${window.location.origin}/oidc/callback`，
  推荐留空，便于同时支持 `localhost` / `127.0.0.1` 及不同 dev 端口；若填写，必须与 LoginOne 白名单完全一致。
- `VITE_OIDC_SCOPE` 需包含平台接口所需的全部 scope（如 `admin:read admin:write sales:read timeseries:read`）。
  LoginOne 授权同意页展示这些 scope 并写入令牌；缺少平台 scope 会出现“登录成功但接口 403”。
- 这些变量属于 Vite **构建期**变量：修改后需重启/重新构建前端，Docker 构建时通过
  `infra/docker-compose.yml` 的 `build.args` 与 `infra/Dockerfile.web` 的 `ARG VITE_OIDC_*` 注入。

### 5. 启动与登录步骤

```bash
# 推荐：一键启动平台 API + 前端 dev，自动加载 infra/.env，Ctrl+C 时自动清理端口
bash scripts/dev_local.sh

# 或手动分别启动
set -a; source infra/.env; set +a
.venv/Scripts/python.exe -m uvicorn core.admin_api.app:app --host 127.0.0.1 --port 8000
pnpm --dir web dev --host 127.0.0.1 --port 5174 --strictPort
```

浏览器访问 `http://127.0.0.1:5174/login`：

1. 选择“企业 OIDC”页签，点击“使用企业账号登录”。
2. 浏览器跳转到 LoginOne 登录门户（`http://localhost:5173/login?oidc_ctx=...`），
   页面横幅显示“领域数据工程化平台 将访问您的以下信息”。
3. 使用 LoginOne 账号（开发环境 `admin / admin123`）登录。
4. 在登录门户的“授权确认”页核对申请应用与 scope，点击“同意并授权”。
5. LoginOne 回调 `http://<平台 origin>/oidc/callback?code=...&state=...`，平台用 `code` 换取令牌，
   写入 `sessionStorage` 后进入平台首页；右上角出现“退出登录”。
6. 点击“退出登录”：清除平台令牌，并跳转 LoginOne `/end_session` 注销 SSO 会话，再回到平台 `/login`。
   此后重新点击“企业 OIDC”会重新要求输入 LoginOne 账号，而不会被旧会话静默回登。

### 6. 登录/退出链路与代码位置

**登录链路：**

1. `web/src/auth.ts#loginWithOidc` 生成随机 `code_verifier` 与 `state` 存入 `sessionStorage`，
   计算 S256 `code_challenge`，拼装授权 URL：
   `response_type=code`、`client_id`、`redirect_uri`、`scope`、`state`、`code_challenge`、`code_challenge_method=S256`，
   若配置了 `VITE_OIDC_AUDIENCE` 则附带 `audience`。
2. LoginOne `GET /auth` 校验 `client_id`、`redirect_uri` 白名单与 PKCE 参数；未登录时携带 `oidc_ctx`
   跳转到其前端登录页；登录成功并确认授权后，通过 `POST /auth/consent` 生成一次性授权码并重定向回调。
3. `web/src/views/OidcCallbackView.vue` → `web/src/auth.ts#handleOidcCallback`：
   - 先处理 IdP 返回的 `error` / `error_description`（如用户拒绝授权的 `access_denied`）；
   - 校验回调 `state` 与 `sessionStorage` 中保存值一致；
   - 以 `application/x-www-form-urlencoded` 向 `VITE_OIDC_TOKEN_URL` 发送
     `grant_type=authorization_code`、`code`、`client_id`、`redirect_uri`、`code_verifier`；
   - 保存 `access_token`（以及可选的 `id_token`）并清除 PKCE/state，路由回 `/`。
4. 前端每次调用 Admin API 均携带 `Authorization: Bearer <access_token>`。
5. 后端 `core/context_gateway/permissions.py` → `core/identity.py#OidcIdentityProvider.resolve` 校验令牌：
   - 用 `PLATFORM_OIDC_JWKS_URL` 拉取公钥并按 `iss` / `aud` / `exp` / `sub` 校验 RS256 签名；
   - **兼容 LoginOne 无 `kid` 的令牌**：当 JWT header 不含 `kid` 时，遍历 JWKS 中
     `alg` / `use` 匹配的签名密钥逐个验签；
   - 将 `scope` 映射为平台 scopes，`sub` 映射为 subject，`tenant`/`tid` 映射为租户，
     缺失时使用 `PLATFORM_OIDC_DEFAULT_TENANT`；
   - 之后的租户隔离、RBAC 与审计与密码登录完全一致。

**退出链路：**

- `web/src/auth.ts#buildOidcLogoutUrl` 在本次为 OIDC 登录（`platform.oidcLogin` 标记）时构造
  `${authority}/end_session?id_token_hint=...&post_logout_redirect_uri=<origin>/login&state=...`。
- `web/src/App.vue#onLogout` 先清理本地令牌（`logout()`），再跳转 LoginOne 注销会话；
  LoginOne 清除 `sid` Cookie 与 Redis 会话后重定向回平台登录页。
- 平台登录态使用 `web/src/auth.ts` 中的 `authRevision` 响应式版本号，
  确保 OIDC 回调写入令牌后 `App.vue` 立即显示“退出登录”按钮。

**主要文件：**

| 文件 | 职责 |
|---|---|
| `web/src/auth.ts` | OIDC 登录跳转、PKCE、回调换取令牌、退出登录 URL、会话清理 |
| `web/src/views/LoginView.vue` | 登录页“用户名密码 / 企业 OIDC”入口 |
| `web/src/views/OidcCallbackView.vue` | `/oidc/callback` 回调页处理 |
| `web/src/router/index.ts` | `/login`、`/oidc/callback` 路由与登录守卫 |
| `web/src/App.vue` | 登录态展示与“退出登录”按钮 |
| `core/identity.py` | `OidcIdentityProvider`（JWKS 验签、无 kid 回退、默认租户、claim 映射） |
| `core/infra/env_keys.py`、`infra/.env.example`、`infra/docker-compose.yml`、`infra/Dockerfile.web` | 环境变量登记、compose 透传、前端构建参数注入 |
| `tests/test_oidc_identity.py` | OIDC 身份映射、过期/错误 audience 拒绝、默认租户、无 kid RS256 验签测试 |
| `scripts/dev_local.sh` | 本地一键启动平台 API + 前端 dev 并在退出时释放端口 |
| `docs/runbook.md`、`docs/decisions/ADR-011-password-and-oidc-login.md` | 运行手册与决策补充 |

### 7. 常见问题排查

| 现象 | 原因与处理 |
|---|---|
| 浏览器跳到 `localhost:5173/error?error=invalid_redirect_uri` | 平台发出的 `redirect_uri` 不在 LoginOne 客户端白名单中。确认浏览器访问的 origin（`localhost`/`127.0.0.1`、端口）并在 LoginOne 客户端补齐对应 `/oidc/callback` 地址；不要在旧端口标签页里重试。 |
| 回调页提示 `OIDC 授权失败: ...` | LoginOne 返回了 `error`/`error_description`（例如拒绝授权 `access_denied`）；按提示重新发起登录或检查 LoginOne 授权配置。 |
| 后端日志 `OIDC token 校验失败: Unable to find a signing key that matches: "None"` | LoginOne 令牌无 `kid`；确认使用当前版 `OidcIdentityProvider`（已实现遍历 JWKS 验签），并检查 JWKS 地址可访问。 |
| 后端日志 `OIDC token 缺少 sub 或 tenant claim` | 未设置 `PLATFORM_OIDC_DEFAULT_TENANT`，且 LoginOne 令牌无 `tenant`/`tid` 声明；按第 3 节配置默认租户。 |
| 登录成功但首页接口 403 | 令牌 `scope` 不足：检查 `VITE_OIDC_SCOPE` 是否包含接口所需 scope（如 `admin:read`、`sales:read`、`timeseries:read`），修改后重启前端。 |
| 登录页点击“使用企业账号登录”提示未配置 | 未设置 `VITE_OIDC_AUTHORITY` 或 `VITE_OIDC_CLIENT_ID`，或修改 `web/.env.local` 后未重启 Vite dev。 |
| 退出后点击“企业 OIDC”无需登录直接进入 | 浏览器仍持有 LoginOne 会话 Cookie：确认退出跳转到了 `http://localhost:3000/end_session`，且 LoginOne 前端会话 Cookie 位于 `localhost` 域。 |
| 容器中 OIDC 登录失败 | 确认 `infra/.env` 同时提供 `PLATFORM_OIDC_*`，并在 `docker compose build web` 时传入 `VITE_OIDC_*` 构建参数；前端 OIDC 变量是构建期注入。 |

### 8. 安全说明

- 浏览器端仅保存短时有效的 `access_token`（及可选 `id_token`）于 `sessionStorage`；`client_secret` 不落地浏览器。
- 生产环境必须使用 HTTPS，并在 LoginOne 中只登记生产回调域名；本地 `infra/.env`、`web/.env.local` 已被忽略，禁止提交。
- 生产应使用 `PLATFORM_ENV=production` 并配置 `PLATFORM_OIDC_ISSUER`、`PLATFORM_OIDC_AUDIENCE`；
  `PLATFORM_OIDC_DEFAULT_TENANT` 仅在 IdP 不提供租户 claim 时使用，其他 IdP 建议通过 `tenant`/`tid` 声明传租户。
- LoginOne 当前不校验请求 scope 是否属于客户端允许子集，接入生产前应在 IdP 侧限制可授权 scope，并按平台 RBAC 最小权限申请。

## 架构约束

1. Agent 永远只和 `MCP Context Gateway` 对话；其余都是内部实现细节。
2. 连接器走集成（Airbyte / MCP Toolbox / 官方时序 MCP），不自研。
3. `event_time`（事实发生）与 `ingest_time`（系统获知）分离，检索默认按前者。
4. 每条 fact 必须带 `provenance` 与 `valid_from/valid_to`，否则不允许返回。
5. "只读"不等于权限边界；越权必须拒绝并写审计，不允许降级返回部分数据。

## 目录

```
contracts/   冻结的 JSON Schema 与工具白名单
semantics/   声明式实体 / 指标 / 字段映射 / 轨迹过滤策略
core/        adapter_sdk / normalization / semantic_layer / compression /
             temporal_memory / context_gateway / governance
adapters/    五个源的适配器（业务 / 视频 / CUA 为离线夹具）
third_party/ 本地 clone 组件 + MANIFEST v2（固定 commit）
core/admin_api/ FastAPI /api/v1
core/governance/ 注入防护 / 轨迹回流 / 评测指标
web/         Vue 3 + TypeScript 前端五页
scripts/     clone / build / verify_offline / dev_up
infra/       docker-compose + 本地 Dockerfile + OTel 配置
vendor/      wheels / npm 离线缓存
evaluations/ 里程碑评测集与执行器
docs/        architecture / runbook / licenses / decisions
```

## 已知限制

- 事件存储与 payload 存储为内存实现，进程重启后丢失；生产替换为 Kafka + S3。
- 身份为静态 token 映射；生产替换为可信 IdP。
- 指标解析仍是关键词匹配（走别名表），未接向量检索。
- Graphiti 适配器未与真实 Neo4j/FalkorDB + LLM 联调；测试走同协议内存后端。
- 时序压缩器异常召回依赖 z-score 阈值，缺客观指标（PRD R7）。
- vus 本地安装缺 cv2 运行依赖；视频/CUA 默认走离线夹具，真实组件只验证导入与 schema。
- AgentNetTool submodule 只部分检出；VideoPipe、Kafka、MinIO、Qdrant、OTel Collector 未本地构建。
- FastMCP 与 Graphiti 仍来自公网 pip，MANIFEST 标记 NONCOMPLIANT，待整改。
- §5.1 适配器重试/降级、`degraded: true` 仍未实现。
- 完全断网尚未在隔离网络命名空间验证；四个脚本提供能力但未全量实跑。
- PRD §12 的 R1–R6（许可 / 协议核实）尚未完成，投产前必须确认。

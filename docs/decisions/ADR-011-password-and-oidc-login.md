# ADR-011：用户名密码与 OIDC 双登录

## 背景

P0 只保留 OIDC 授权码 + PKCE。部分部署环境仍需本地用户名密码登录，但必须避免明文密码、长期静态 token 和绕过统一权限网关。

## 决策

- 新增本地 JSON 用户库，密码使用 PBKDF2-HMAC-SHA256 + 随机盐摘要存储，不保存明文。
- `POST /api/v1/auth/password` 校验用户名密码，成功后签发 1 小时有效期的 HS256 平台 JWT。
- 平台 JWT 携带 `sub`、`tenant`、`scope`、`iss`、`aud`、`exp`，由 `LocalTokenIssuer` 校验并转换为统一 `Identity`。
- `CompositeIdentityProvider` 依次尝试 OIDC、本地 JWT、开发静态令牌；下游权限网关只看到统一身份。
- 前端登录页同时提供用户名密码与企业 OIDC 两个入口，两种登录共用 session token 存储。
- 生产环境必须配置 `PLATFORM_PASSWORD_JWT_SECRET`、`PLATFORM_USER_STORE` 与 OIDC 参数；缺密钥时 fail-closed。

## 备选

- 前端表单复用开发静态 token：身份可伪造，否决。
- 密码走 IdP ROPC：依赖 IdP 非标准能力，当前用户选择本地用户库方案。
- 用长期 API Key 替代 JWT：无法表达短期有效期与标准 claim，否决。

## 后果

- 用户密码由本地用户库负责，必须配合密钥轮换、最小权限 scope 和登录审计。
- `config/users.json` 只用于开发/评测，生产必须挂载外部用户库并设置强随机 JWT 密钥。
- OIDC 登录链路保持不变；两种 token 最终都经 Bearer 注入并复用同一 RBAC。

## 补充：LoginOne OIDC Provider 兼容（2026-12-16）

- 平台现有 `LoginView.vue` 的“企业 OIDC”入口直接对接 LoginOne 授权页（授权码 + PKCE S256），不内嵌 iframe、不代理用户密码。
- 因 LoginOne `access_token` 缺少 `kid` header 与 `tenant` claim：`OidcIdentityProvider` 在无 `kid` 时遍历 JWKS 中 `alg`/`use` 匹配的签名密钥逐个验签；新增 `PLATFORM_OIDC_DEFAULT_TENANT` 作为缺失 tenant/tid 时的默认租户，未配置时行为与原先一致（拒绝）。
- 前端 `auth.ts` 将空的 `VITE_OIDC_*` 视为未配置（回退默认值），并在回调中处理 IdP 返回的 `error`/`error_description`。
- LoginOne 客户端注册与前后端联调变量见 `docs/runbook.md`“LoginOne 统一身份认证接入”；`infra/docker-compose.yml` 的 admin-api 已透传 `PLATFORM_OIDC_*` 变量。

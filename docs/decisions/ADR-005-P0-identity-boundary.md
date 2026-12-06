# ADR-005：P0 身份边界与 OIDC 接入

## 背景

M0–M3 把 `auth_token` 暴露为 MCP 工具参数，Admin API 使用 `X-Auth-Token`，前端存在硬编码 `token-admin` 兜底。Agent 只要能调用工具就能自行提交令牌，违背“身份必须由可信传输层注入”的约束，无法上线。

## 决策

- MCP 工具契约升级到 `1.1.0`：`auth_token` 从所有工具参数与必填参数中移除，顶层声明 `auth.mode: transport_injected`。
- 服务层通过 `core/auth_context.py` 的 `ContextVar` 获取令牌；`PLATFORM_ENV=production` 时显式令牌参数直接拒绝。
- 身份提供者可插拔：生产使用 `OidcIdentityProvider` 校验 JWKS/RS256；开发评测保留 `StaticIdentityProvider`。
- Admin API 接受标准 `Authorization: Bearer <token>`，`X-Auth-Token` 仅作为本地兼容；请求期间同样注入身份上下文。
- 前端移除硬编码 token，改为 OIDC 授权码 + PKCE 登录，API 调用统一使用 Bearer。

## 备选

- 继续让 Agent 传 token：实现简单，但身份可被伪造，直接否决。
- 只在网关内校验 scope、不管传输层：无法满足多租户与审计主体可信要求。
- 使用 API Key 静态映射：适合机器对机器，不适合用户交互与租户联邦。

## 后果

- 所有 MCP/Admin 请求必须绑定可信传输层；P3 的 stdio/SSE 入口负责实际注入令牌。
- 生产环境未配置 `PLATFORM_OIDC_ISSUER` / `PLATFORM_OIDC_AUDIENCE` 时启动 fail-closed。
- 开发静态令牌只能用于本地评测，禁止进入生产配置。
- JWT 依赖显式化为 `PyJWT[crypto]`，离线锁文件已更新。

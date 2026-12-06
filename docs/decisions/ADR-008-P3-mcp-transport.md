# ADR-008：P3 MCP 真实传输层

## 背景

M0–M3 只验证进程内 `FastMCP.call_tool()`，`auth_token` 也曾暴露在工具参数里。真实 Agent 必须通过 stdio/SSE 调用网关，并由可信传输层注入身份。

## 决策

- 新增 `python -m core.context_gateway` 入口，支持 `--transport stdio|sse`。
- stdio 从 `PLATFORM_MCP_AUTH_TOKEN` 读取令牌，并在 `auth_context` 内运行 FastMCP；Agent 无法通过工具参数传身份。
- SSE 使用 `AuthHeaderMiddleware` 解析 `Authorization: Bearer`，按请求注入身份；无令牌直接 401。
- `--bootstrap-fixtures` 仅用于本地开发，生产不得使用夹具数据。

## 备选

- 继续只支持进程内调用：无法满足真实 Agent 接入。
- 在工具参数里传 token：身份可伪造，已在 P0 否决。
- SSE 不设认证中间件：会绕过统一权限网关。

## 后果

- 传输层身份注入已可测试，但 FastMCP 仍来自公网 pip，§5.3 合规缺口留待 P5。
- SSE 的跨进程真实会话、stdio 的 MCP 客户端端到端握手仍需在本地组件构建后复验。
- CLI 入口不会自动灌入生产数据；生产通过持久化存储装配。

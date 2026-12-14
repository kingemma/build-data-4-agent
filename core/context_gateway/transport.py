"""MCP 传输层：stdio 环境变量注入，SSE Bearer 请求注入。"""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

from starlette.responses import Response

from core.auth_context import auth_context, current_auth_token
from core.context_gateway.server import ContextGateway
from core.errors import AuthenticationError
from core.infra import env_keys

Scope = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[dict[str, Any]]]
Send = Callable[[dict[str, Any]], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]


def token_from_headers(headers: list[tuple[bytes, bytes]]) -> str | None:
    for raw_name, raw_value in headers:
        if raw_name.lower() != b"authorization":
            continue
        value = raw_value.decode("latin-1").strip()
        if value.lower().startswith("bearer "):
            return value[7:].strip()
    return None


class AuthHeaderMiddleware:
    """SSE/HTTP 请求级身份注入；无 Bearer 令牌直接拒绝。"""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        token = token_from_headers(list(scope.get("headers", [])))
        if not token:
            response = Response("缺少 Bearer 身份令牌", status_code=401)
            await response(scope, receive, send)
            return
        with auth_context(token):
            await self._app(scope, receive, send)


def create_sse_app(
    gateway: ContextGateway, *, mount_path: str | None = None
) -> AuthHeaderMiddleware:
    """返回带身份注入的 SSE ASGI 应用。"""
    _ = mount_path
    return AuthHeaderMiddleware(gateway.mcp.sse_app())


def run_stdio(gateway: ContextGateway, token: str | None = None) -> None:
    """stdio 进程令牌来自可信启动环境，Agent 无法自行传入。"""
    resolved = token or os.getenv(env_keys.MCP_AUTH_TOKEN)
    if not resolved:
        raise AuthenticationError("stdio 传输必须设置 PLATFORM_MCP_AUTH_TOKEN")
    with auth_context(resolved):
        gateway.mcp.run(transport="stdio")


def _serve_asgi(app: ASGIApp, *, host: str, port: int) -> None:
    """用本地 uvicorn 托管 ASGI 应用；独立出来便于传输测试注入。"""
    import uvicorn

    uvicorn.run(app, host=host, port=port)


def run_sse(
    gateway: ContextGateway,
    *,
    host: str,
    port: int,
    serve: Callable[[ASGIApp], None] | None = None,
) -> None:
    """SSE 走带 Bearer 中间件的 ASGI 应用，身份按请求注入。"""
    app = create_sse_app(gateway)
    if serve is not None:
        serve(app)
        return
    _serve_asgi(app, host=host, port=port)


def current_token_for_test() -> str | None:
    """供跨进程/传输测试读取当前注入值。"""
    return current_auth_token()
"""P3 传输层：SSE Bearer 注入与 stdio 环境令牌注入。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from core.auth_context import current_auth_token
from core.context_gateway.transport import AuthHeaderMiddleware, run_sse, run_stdio
from core.errors import AuthenticationError


async def test_sse_middleware_injects_bearer_token():
    seen: list[str | None] = []

    async def app(scope: dict[str, Any], receive: Any, send: Any) -> None:
        seen.append(current_auth_token())

    middleware = AuthHeaderMiddleware(app)
    scope = {
        "type": "http",
        "headers": [(b"authorization", b"Bearer token-sales-read")],
    }

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        _ = message

    await middleware(scope, receive, send)
    assert seen == ["token-sales-read"]


async def test_sse_middleware_rejects_missing_token():
    messages: list[dict[str, Any]] = []

    async def app(scope: dict[str, Any], receive: Any, send: Any) -> None:
        raise AssertionError("不应调用下游应用")

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        messages.append(message)

    await AuthHeaderMiddleware(app)(
        {"type": "http", "headers": []}, receive, send
    )
    assert messages[0]["status"] == 401


def test_run_sse_serves_middleware_wrapped_app():
    captured: dict[str, Any] = {}

    class FakeMCP:
        def sse_app(self) -> Any:
            async def inner(scope: dict[str, Any], receive: Any, send: Any) -> None:
                captured["token"] = current_auth_token()

            return inner

    def fake_serve(app: Any) -> None:
        captured["app"] = app

    run_sse(
        SimpleNamespace(mcp=FakeMCP()),
        host="127.0.0.1",
        port=8765,
        serve=fake_serve,
    )
    assert isinstance(captured["app"], AuthHeaderMiddleware)


def test_stdio_requires_environment_token(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("PLATFORM_MCP_AUTH_TOKEN", raising=False)
    with pytest.raises(AuthenticationError, match="PLATFORM_MCP_AUTH_TOKEN"):
        run_stdio(SimpleNamespace(mcp=SimpleNamespace()))


def test_stdio_injects_environment_token(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PLATFORM_MCP_AUTH_TOKEN", "token-sales-read")
    seen: dict[str, Any] = {}

    class FakeMCP:
        def run(self, *, transport: str) -> None:
            seen["transport"] = transport
            seen["token"] = current_auth_token()

    run_stdio(SimpleNamespace(mcp=FakeMCP()))
    assert seen == {"transport": "stdio", "token": "token-sales-read"}

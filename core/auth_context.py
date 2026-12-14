"""可信传输层身份注入。身份令牌不得作为 MCP 工具参数暴露给 Agent。"""

from __future__ import annotations

import os
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator

from core.errors import AuthenticationError
from core.infra import env_keys

_AUTH_TOKEN: ContextVar[str | None] = ContextVar("auth_token", default=None)


def current_auth_token() -> str | None:
    """读取当前上下文中由传输层注入的身份令牌。"""
    return _AUTH_TOKEN.get()


@contextmanager
def auth_context(token: str) -> Iterator[None]:
    """在作用域内注入身份令牌；用于 MCP 传输层与进程内测试。"""
    if not token:
        raise AuthenticationError("身份令牌不能为空")
    marker = _AUTH_TOKEN.set(token)
    try:
        yield
    finally:
        _AUTH_TOKEN.reset(marker)


def resolve_auth_token(explicit: str | None = None) -> str:
    """解析服务层令牌：生产环境只接受上下文注入，开发环境兼容显式参数。"""
    if explicit is not None and os.getenv(env_keys.ENV, "development") == "production":
        raise AuthenticationError("生产环境禁止通过参数传递身份令牌")
    token = explicit or current_auth_token()
    if not token:
        raise AuthenticationError("缺少身份令牌；请由可信传输层注入")
    return token
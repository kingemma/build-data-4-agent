"""SDK 层重试、退避与 OTel 调用追踪。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import contextmanager
from typing import Iterator, TypeVar

from opentelemetry import trace

from core.errors import AuthExpiredAdapterError, RetryableAdapterError

T = TypeVar("T")
AuthRefresher = Callable[[str], Awaitable[None]]


class AuthRefreshRegistry:
    """按 source_id 注册凭据刷新器；未注册时刷新即抛错，保持 fail-closed。"""

    def __init__(self) -> None:
        self._callbacks: dict[str, AuthRefresher] = {}

    def register(self, source_id: str, callback: AuthRefresher) -> None:
        self._callbacks[source_id] = callback

    async def refresh(self, source_id: str) -> None:
        callback = self._callbacks.get(source_id)
        if callback is None:
            raise AuthExpiredAdapterError(
                f"来源 {source_id} 未注册凭据刷新流程", source_id=source_id
            )
        await callback(source_id)


@contextmanager
def traced_adapter_call(source_id: str, operation: str) -> Iterator[None]:
    tracer = trace.get_tracer("domain-data-platform.adapter-sdk")
    with tracer.start_as_current_span(
        "adapter.call",
        attributes={"adapter.source_id": source_id, "adapter.operation": operation},
        record_exception=True,
    ):
        yield


async def retry_with_backoff(
    operation: Callable[[], Awaitable[T]],
    *,
    attempts: int = 3,
    base_delay: float = 0.1,
    max_delay: float = 1.0,
    refresh_auth: AuthRefresher | None = None,
) -> T:
    """重试 Retryable；AuthExpired 先刷新凭据再试一次；Fatal 立即上抛。

    刷新只做一次，避免错误凭据导致无限循环；无回调时保持 fail-closed。
    """
    if attempts < 1:
        raise ValueError("attempts 必须为正整数")
    refreshed = False
    for attempt in range(1, attempts + 1):
        try:
            return await operation()
        except AuthExpiredAdapterError as exc:
            if refresh_auth is None or refreshed:
                raise
            refreshed = True
            await refresh_auth(exc.source_id)
            continue
        except RetryableAdapterError:
            if attempt == attempts:
                raise
            await asyncio.sleep(min(max_delay, base_delay * (2 ** (attempt - 1))))
    raise AssertionError("unreachable")

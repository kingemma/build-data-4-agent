"""运行时列脱敏上下文：在 payload 读取边界按当前身份即时生效。

Agent 工具的每次调用由 GatewayService 建立 mask_scope，payload 存储包装器
在该作用域内读取身份并对返回给上层的 payload 应用列 mask；摄入等无身份
链路保持原始数据不变。
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterator

from core.identity import Identity

_CURRENT_IDENTITY: ContextVar[Identity | None] = ContextVar("payload_mask_identity", default=None)
_MASKED_COLUMNS: ContextVar[list[str] | None] = ContextVar("payload_masked_columns", default=None)


def current_identity() -> Identity | None:
    return _CURRENT_IDENTITY.get()


def masked_columns() -> list[str]:
    return list(_MASKED_COLUMNS.get() or [])


def record_masked(asset_ref: str, column: str) -> None:
    columns = _MASKED_COLUMNS.get()
    if columns is not None:
        columns.append(f"{asset_ref}.{column}")


@contextmanager
def mask_scope(identity: Identity) -> Iterator[list[str]]:
    columns: list[str] = []
    identity_token = _CURRENT_IDENTITY.set(identity)
    columns_token = _MASKED_COLUMNS.set(columns)
    try:
        yield columns
    finally:
        _MASKED_COLUMNS.reset(columns_token)
        _CURRENT_IDENTITY.reset(identity_token)


class PolicyAwarePayloadStore:
    """包装任意 PayloadStore，在 Agent 调用上下文中应用列脱敏。"""

    def __init__(self, inner: Any, permissions: Any) -> None:
        self._inner = inner
        self._permissions = permissions

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def load(self, ref: str) -> dict[str, Any]:
        payload = await self._inner.load(ref)
        identity = current_identity()
        if identity is None:
            return payload
        return self._permissions.mask_for_identity(identity, payload)

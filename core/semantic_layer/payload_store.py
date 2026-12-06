"""原始 payload 存储抽象。对应 PRD 的 S3 兼容对象存储。"""

from __future__ import annotations

from typing import Any, Protocol


class PayloadStore(Protocol):
    async def load(self, ref: str) -> dict[str, Any]: ...


class InMemoryPayloadStore:
    def __init__(self, payloads: dict[str, dict[str, Any]] | None = None) -> None:
        self._payloads = dict(payloads or {})

    def add(self, ref: str, payload: dict[str, Any]) -> None:
        self._payloads[ref] = payload

    async def load(self, ref: str) -> dict[str, Any]:
        if ref not in self._payloads:
            raise KeyError(f"payload 不存在: {ref}")
        return dict(self._payloads[ref])

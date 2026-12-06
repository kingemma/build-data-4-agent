"""把适配器产出的事件校验后写入事件存储。"""

from __future__ import annotations

from collections.abc import AsyncIterator

from core.adapter_sdk.base import SourceAdapter
from core.contract_validation import validate
from core.models import UnifiedEvent
from core.normalization.event_store import EventStore


class NormalizationService:
    def __init__(self, event_store: EventStore) -> None:
        self._event_store = event_store

    async def ingest(self, adapter: SourceAdapter, cursor: str | None = None) -> int:
        count = 0
        async for event in adapter.fetch(cursor):
            validate(event.model_dump(mode="json"), "unified_event.schema.json")
            await self._event_store.append(event)
            count += 1
        return count

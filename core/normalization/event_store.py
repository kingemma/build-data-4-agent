"""事件存储。M0 用内存实现跑通闭环；生产替换为 Kafka + S3 证据引用。"""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

from opentelemetry import trace

from core.models import UnifiedEvent


class EventStore(Protocol):
    async def append(self, event: UnifiedEvent) -> None: ...

    async def search(
        self,
        *,
        tenant: str,
        query: str,
        as_of: datetime | None,
        limit: int,
    ) -> list[UnifiedEvent]: ...

    async def get_by_ids(self, *, tenant: str, event_ids: list[str]) -> list[UnifiedEvent]: ...


class InMemoryEventStore:
    """tenant 是必填参数：缺 tenant 的查询在类型层面就无法构造。"""

    def __init__(self) -> None:
        self._events: dict[str, list[UnifiedEvent]] = {}

    async def append(self, event: UnifiedEvent) -> None:
        tenant_events = self._events.setdefault(event.acl.tenant, [])
        if any(existing.event_id == event.event_id for existing in tenant_events):
            return
        tenant_events.append(event)

    async def search(
        self,
        *,
        tenant: str,
        query: str,
        as_of: datetime | None,
        limit: int,
    ) -> list[UnifiedEvent]:
        if not tenant:
            raise ValueError("tenant 不可为空")
        tracer = trace.get_tracer("domain-data-platform.storage")
        with tracer.start_as_current_span(
            "storage.event_store.search",
            attributes={"storage.tenant": tenant, "storage.query": query[:100]},
        ):
            lowered = query.strip().lower()
            matches: list[UnifiedEvent] = []
            for event in self._events.get(tenant, []):
                if as_of is not None and event.event_time > as_of:
                    continue
                if lowered and not self._matches(event, lowered):
                    continue
                matches.append(event)
            matches.sort(key=lambda item: item.event_time, reverse=True)
            return matches[:limit]

    async def get_by_ids(self, *, tenant: str, event_ids: list[str]) -> list[UnifiedEvent]:
        if not tenant:
            raise ValueError("tenant 不可为空")
        wanted = set(event_ids)
        return [
            event
            for event in self._events.get(tenant, [])
            if event.event_id in wanted
        ]

    @staticmethod
    def _matches(event: UnifiedEvent, lowered_query: str) -> bool:
        haystacks = [
            *[tag.lower() for tag in event.semantic_tags],
            event.entity_ref.type.lower(),
            event.entity_ref.id.lower(),
            event.source_id.lower(),
        ]
        if any(term in lowered_query or lowered_query in term for term in haystacks if term):
            return True
        return lowered_query in event.model_dump_json(ensure_ascii=False).lower()

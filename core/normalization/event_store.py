"""事件存储。M0 用内存实现跑通闭环；生产替换为 Kafka + S3 证据引用。"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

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

class FileEventStore:
    """SQLite 文件型事件存储；开发态默认持久化，重启不丢。"""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self._path) as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS events (
                    event_id TEXT NOT NULL,
                    tenant TEXT NOT NULL,
                    event_time TEXT NOT NULL,
                    document TEXT NOT NULL,
                    PRIMARY KEY (tenant, event_id)
                )
                """
            )

    async def append(self, event: UnifiedEvent) -> None:
        with sqlite3.connect(self._path) as connection:
            connection.execute(
                "INSERT OR IGNORE INTO events (event_id, tenant, event_time, document) VALUES (?, ?, ?, ?)",
                (
                    event.event_id,
                    event.acl.tenant,
                    event.event_time.isoformat(),
                    event.model_dump_json(ensure_ascii=False),
                ),
            )

    async def search(
        self, *, tenant: str, query: str, as_of: datetime | None, limit: int
    ) -> list[UnifiedEvent]:
        if not tenant:
            raise ValueError("tenant 不可为空")
        tracer = trace.get_tracer("domain-data-platform.storage")
        with tracer.start_as_current_span(
            "storage.event_store.search",
            attributes={"storage.tenant": tenant, "storage.query": query[:100]},
        ):
            with sqlite3.connect(self._path) as connection:
                rows = connection.execute(
                    "SELECT document, event_time FROM events WHERE tenant = ? ORDER BY event_time DESC",
                    (tenant,),
                ).fetchall()
            lowered = query.strip().lower()
            matches: list[UnifiedEvent] = []
            for document, event_time in rows:
                event = UnifiedEvent.model_validate_json(document)
                if as_of is not None and event.event_time > as_of:
                    continue
                if lowered and not InMemoryEventStore._matches(event, lowered):
                    continue
                matches.append(event)
            return matches[:limit]

    async def get_by_ids(self, *, tenant: str, event_ids: list[str]) -> list[UnifiedEvent]:
        if not tenant or not event_ids:
            return []
        tracer = trace.get_tracer("domain-data-platform.storage")
        with tracer.start_as_current_span(
            "storage.event_store.get_by_ids",
            attributes={"storage.tenant": tenant, "storage.event_count": len(event_ids)},
        ):
            placeholders = ",".join("?" for _ in event_ids)
            with sqlite3.connect(self._path) as connection:
                rows = connection.execute(
                    f"SELECT document FROM events WHERE tenant = ? AND event_id IN ({placeholders})",
                    (tenant, *event_ids),
                ).fetchall()
            return [UnifiedEvent.model_validate_json(row[0]) for row in rows]

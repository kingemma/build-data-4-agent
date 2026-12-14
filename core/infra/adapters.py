"""PRD 生产存储适配器：Kafka + Qdrant、MinIO、持久化 trace。"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from typing import Any

import httpx
from sqlalchemy import Column, DateTime, String, Text, insert, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from core.errors import ComponentUnavailableError
from core.governance.trace_feedback import AgentTrace, AgentTraceV2
from core.infra.config import module_available
from core.models import UnifiedEvent
from core.normalization.event_store import InMemoryEventStore


class KafkaEventStore:
    """Kafka 作为事件日志，Qdrant 作为 tenant 隔离的检索索引。"""

    def __init__(self, bootstrap: str, topic: str, qdrant_url: str) -> None:
        if not module_available("aiokafka"):
            raise ComponentUnavailableError("Kafka 事件存储需要本地 aiokafka 组件")
        self._bootstrap = bootstrap
        self._topic = topic
        self._qdrant_url = qdrant_url.rstrip("/")
        self._collection = "domain_events"
        self._producer: Any | None = None
        self._lock = asyncio.Lock()

    async def append(self, event: UnifiedEvent) -> None:
        producer = await self._get_producer()
        value = event.model_dump_json(ensure_ascii=False).encode("utf-8")
        await producer.send(self._topic, key=event.acl.tenant.encode(), value=value)
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.put(
                f"{self._qdrant_url}/collections/{self._collection}/points",
                json={
                    "points": [{
                        "id": event.event_id,
                        "vector": [0.0],
                        "payload": {
                            "tenant": event.acl.tenant,
                            "event": json.loads(value.decode("utf-8")),
                        },
                    }]
                },
            )
            response.raise_for_status()

    async def search(
        self, *, tenant: str, query: str, as_of: datetime | None, limit: int
    ) -> list[UnifiedEvent]:
        payload = {
            "filter": {"must": [{"key": "tenant", "match": {"value": tenant}}]},
            "limit": limit,
            "with_payload": True,
        }
        points = await self._points("scroll", payload)
        matches: list[UnifiedEvent] = []
        for point in points:
            raw = (point.get("payload") or {}).get("event")
            if not raw:
                continue
            event = UnifiedEvent.model_validate(raw)
            if as_of is not None and event.event_time > as_of:
                continue
            if query.strip() and not InMemoryEventStore._matches(
                event, query.strip().lower()
            ):
                continue
            matches.append(event)
        matches.sort(key=lambda item: item.event_time, reverse=True)
        return matches[:limit]

    async def get_by_ids(self, *, tenant: str, event_ids: list[str]) -> list[UnifiedEvent]:
        if not event_ids:
            return []
        points = await self._points(
            "points", {"ids": event_ids, "with_payload": True}
        )
        events: list[UnifiedEvent] = []
        for point in points:
            raw = (point.get("payload") or {}).get("event")
            if not raw:
                continue
            event = UnifiedEvent.model_validate(raw)
            if event.acl.tenant == tenant:
                events.append(event)
        return events

    async def _get_producer(self) -> Any:
        async with self._lock:
            if self._producer is None:
                from aiokafka import AIOKafkaProducer

                producer = AIOKafkaProducer(bootstrap_servers=self._bootstrap)
                await producer.start()
                self._producer = producer
            return self._producer

    async def _points(self, operation: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.post(
                f"{self._qdrant_url}/collections/{self._collection}/{operation}",
                json=payload,
            )
            response.raise_for_status()
            result = response.json().get("result", {})
        if isinstance(result, list):
            return result
        return list(result.get("points", []))

    async def close(self) -> None:
        if self._producer is not None:
            await self._producer.stop()
            self._producer = None


class MinioPayloadStore:
    """S3 兼容对象存储中的原始 payload。"""

    def __init__(
        self,
        endpoint: str,
        access_key: str,
        secret_key: str,
        *,
        secure: bool = False,
    ) -> None:
        if not module_available("minio"):
            raise ComponentUnavailableError("MinIO payload 存储需要本地 minio SDK")
        from minio import Minio

        self._client = Minio(endpoint, access_key, secret_key, secure=secure)

    async def load(self, ref: str) -> dict[str, Any]:
        if not ref.startswith("s3://"):
            raise KeyError(f"不支持的 payload 引用: {ref}")
        bucket, _, object_name = ref[5:].partition("/")
        if not bucket or not object_name:
            raise KeyError(f"payload 引用格式错误: {ref}")

        def read_object() -> dict[str, Any]:
            response = self._client.get_object(bucket, object_name)
            try:
                return json.loads(response.read().decode("utf-8"))
            finally:
                response.close()
                response.release_conn()

        return await asyncio.to_thread(read_object)


class TraceBase(DeclarativeBase):
    pass


class TraceRecord(TraceBase):
    __tablename__ = "agent_traces"

    trace_id: Any = Column(String(26), primary_key=True)
    occurred_at: Any = Column(DateTime(timezone=True), nullable=False)
    tenant: Any = Column(String(256), nullable=False)
    tool: Any = Column(String(128), nullable=False)
    payload: Any = Column(Text, nullable=False)


class TraceRecordV2(TraceBase):
    __tablename__ = "agent_traces_v2"

    trace_id: Any = Column(String(26), primary_key=True)
    occurred_at: Any = Column(DateTime(timezone=True), nullable=False)
    tenant: Any = Column(String(256), nullable=False)
    tool: Any = Column(String(128), nullable=False)
    payload: Any = Column(Text, nullable=False)


class PersistentTraceStore:
    """SQLAlchemy 持久化轨迹；数据库 URL 由生产配置指定。"""

    def __init__(self, database_url: str) -> None:
        self._engine: AsyncEngine = create_async_engine(database_url)
        self._sessions = async_sessionmaker(self._engine, expire_on_commit=False)

    async def initialize(self) -> None:
        async with self._engine.begin() as connection:
            await connection.run_sync(TraceBase.metadata.create_all)

    async def close(self) -> None:
        await self._engine.dispose()

    async def add(self, trace: AgentTrace) -> None:
        payload = trace.model_dump_json()
        async with self._sessions() as session:
            existing = await session.get(TraceRecord, trace.trace_id)
            if existing is None:
                await session.execute(
                    insert(TraceRecord).values(
                        trace_id=trace.trace_id,
                        occurred_at=trace.occurred_at,
                        tenant=trace.tenant,
                        tool=trace.tool,
                        payload=payload,
                    )
                )
            else:
                existing.occurred_at = trace.occurred_at
                existing.tenant = trace.tenant
                existing.tool = trace.tool
                existing.payload = payload
            await session.commit()

    async def list(self, *, tenant: str, tool: str | None = None) -> list[AgentTrace]:
        statement = select(TraceRecord).where(TraceRecord.tenant == tenant)
        if tool is not None:
            statement = statement.where(TraceRecord.tool == tool)
        statement = statement.order_by(TraceRecord.occurred_at)
        async with self._sessions() as session:
            rows = (await session.scalars(statement)).all()
        return [AgentTrace.model_validate_json(row.payload) for row in rows]

    async def add_v2(self, trace: AgentTraceV2) -> None:
        payload = trace.model_dump_json()
        async with self._sessions() as session:
            existing = await session.get(TraceRecordV2, trace.trace_id)
            if existing is None:
                await session.execute(
                    insert(TraceRecordV2).values(
                        trace_id=trace.trace_id,
                        occurred_at=trace.occurred_at,
                        tenant=trace.tenant,
                        tool=trace.tool,
                        payload=payload,
                    )
                )
            else:
                existing.occurred_at = trace.occurred_at
                existing.tenant = trace.tenant
                existing.tool = trace.tool
                existing.payload = payload
            await session.commit()

    async def list_v2(
        self, *, tenant: str, tool: str | None = None
    ) -> list[AgentTraceV2]:
        statement = select(TraceRecordV2).where(TraceRecordV2.tenant == tenant)
        if tool is not None:
            statement = statement.where(TraceRecordV2.tool == tool)
        statement = statement.order_by(TraceRecordV2.occurred_at)
        async with self._sessions() as session:
            rows = (await session.scalars(statement)).all()
        return [AgentTraceV2.model_validate_json(row.payload) for row in rows]

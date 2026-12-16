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


class KafkaEventStore:
    """Kafka 作为事件日志，Qdrant 作为 tenant 隔离的检索索引（真实 embedding + 混合重排）。"""

    def __init__(
        self,
        bootstrap: str,
        topic: str,
        qdrant_url: str,
        *,
        embedding_provider: Any | None = None,
        reranker: Any | None = None,
        retrieval_config: Any | None = None,
        collection: str = "domain_events",
    ) -> None:
        if not module_available("aiokafka"):
            raise ComponentUnavailableError("Kafka 事件存储需要本地 aiokafka 组件")
        if embedding_provider is None or reranker is None or retrieval_config is None:
            from core.retrieval.runtime import retrieval_runtime_from_env

            runtime = retrieval_runtime_from_env()
            embedding_provider = embedding_provider or runtime.embedding_provider
            reranker = reranker or runtime.reranker
            retrieval_config = retrieval_config or runtime.config
        self._bootstrap = bootstrap
        self._topic = topic
        self._qdrant_url = qdrant_url.rstrip("/")
        self._collection = collection
        self._embedding = embedding_provider
        self._reranker = reranker
        self._config = retrieval_config
        self._collection_dim: int | None = None
        self._producer: Any | None = None
        self._lock = asyncio.Lock()

    @staticmethod
    def _point_id(event_id: str) -> str:
        import uuid

        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"urn:event:{event_id}"))

    @staticmethod
    def _document_text(event: UnifiedEvent) -> str:
        return " ".join(
            part
            for part in (
                event.source_id,
                event.entity_ref.type,
                event.entity_ref.id,
                " ".join(event.semantic_tags),
                event.model_dump_json(),
            )
            if part
        )

    async def _ensure_collection(self, dimension: int) -> None:
        if self._collection_dim == dimension:
            return
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.put(
                    f"{self._qdrant_url}/collections/{self._collection}",
                    json={"vectors": {"size": dimension, "distance": "Cosine"}},
                )
                response.raise_for_status()
        except httpx.HTTPError as exc:
            raise ComponentUnavailableError(f"Qdrant 集合初始化失败: {exc}") from exc
        self._collection_dim = dimension

    async def append(self, event: UnifiedEvent) -> None:
        producer = await self._get_producer()
        value = event.model_dump_json(ensure_ascii=False).encode("utf-8")
        await producer.send(self._topic, key=event.acl.tenant.encode(), value=value)
        text = self._document_text(event)
        vectors = await self._embedding.embed([text])
        if not vectors:
            raise ComponentUnavailableError("embedding provider 返回空向量")
        vector = vectors[0]
        await self._ensure_collection(len(vector))
        await self._points(
            "points?wait=true",
            {
                "points": [{
                    "id": self._point_id(event.event_id),
                    "vector": vector,
                    "payload": {
                        "tenant": event.acl.tenant,
                        "scopes": list(event.acl.scopes),
                        "event_ts": event.event_time.timestamp(),
                        "event_time": event.event_time.isoformat(),
                        "event_id": event.event_id,
                        "text": text,
                        "event": json.loads(value.decode("utf-8")),
                    },
                }]
            },
        )

    async def search(
        self, *, tenant: str, query: str, as_of: datetime | None, limit: int
    ) -> list[UnifiedEvent]:
        if not tenant:
            raise ValueError("tenant 不可为空")
        must: list[dict[str, Any]] = [
            {"key": "tenant", "match": {"value": tenant}}
        ]
        if as_of is not None:
            must.append({"key": "event_ts", "range": {"lte": as_of.timestamp()}})
        query_text = query.strip()
        if not query_text:
            points = await self._points(
                "points/scroll",
                {
                    "filter": {"must": must},
                    "limit": limit,
                    "with_payload": True,
                },
            )
            events: list[UnifiedEvent] = []
            for point in points:
                event = self._event_from_point(point, tenant)
                if event is not None and (as_of is None or event.event_time <= as_of):
                    events.append(event)
            events.sort(key=lambda item: item.event_time, reverse=True)
            return events[:limit]

        query_vector = (await self._embedding.embed([query_text]))[0]
        await self._ensure_collection(len(query_vector))
        try:
            points = await self._points(
                "points/search",
                {
                    "vector": query_vector,
                    "filter": {"must": must},
                    "limit": max(limit * 5, limit),
                    "with_payload": True,
                },
            )
        except httpx.HTTPError as exc:
            raise ComponentUnavailableError(f"Qdrant 向量检索失败: {exc}") from exc
        from core.retrieval.providers import lexical_similarity

        settings = self._config.hybrid
        vector_only_recall = bool(
            self._embedding.describe().get("endpoint_configured")
        )
        candidates: list[tuple[UnifiedEvent, str, float, float, float]] = []
        for point in points:
            event = self._event_from_point(point, tenant)
            if event is None:
                continue
            if as_of is not None and event.event_time > as_of:
                continue
            text = str((point.get("payload") or {}).get("text") or self._document_text(event))
            vector_score = max(0.0, float(point.get("score", 0.0)))
            keyword_score = lexical_similarity(query_text, text)
            if keyword_score <= 0.0 and not (
                vector_only_recall and vector_score >= settings.min_vector_score
            ):
                continue
            pre_score = (
                keyword_score * settings.keyword_weight
                + vector_score * settings.vector_weight
            ) / max(settings.keyword_weight + settings.vector_weight, 1e-9)
            candidates.append((event, text, keyword_score, vector_score, pre_score))
        if not candidates:
            return []
        candidates.sort(
            key=lambda item: (-item[4], -item[0].event_time.timestamp(), item[0].event_id)
        )
        top = candidates[: max(1, settings.top_k, limit)]
        rerank_scores: list[float] = [0.0] * len(top)
        if settings.rerank_weight > 0:
            rerank_scores = await self._reranker.rerank(
                query_text, [item[1] for item in top]
            )
        total_weight = max(
            settings.keyword_weight + settings.vector_weight + settings.rerank_weight,
            1e-9,
        )
        fused: list[tuple[float, UnifiedEvent]] = []
        for item, rerank in zip(top, rerank_scores):
            final = (
                item[2] * settings.keyword_weight
                + item[3] * settings.vector_weight
                + float(rerank) * settings.rerank_weight
            ) / total_weight
            fused.append((final, item[0]))
        fused.sort(key=lambda pair: (-pair[0], -pair[1].event_time.timestamp(), pair[1].event_id))
        return [event for _, event in fused[:limit]]

    @staticmethod
    def _event_from_point(point: dict[str, Any], tenant: str) -> UnifiedEvent | None:
        payload = point.get("payload") or {}
        raw = payload.get("event")
        if not raw:
            return None
        try:
            event = UnifiedEvent.model_validate(raw)
        except ValueError:
            return None
        return event if event.acl.tenant == tenant else None

    async def get_by_ids(self, *, tenant: str, event_ids: list[str]) -> list[UnifiedEvent]:
        if not event_ids:
            return []
        points = await self._points(
            "points",
            {"ids": [self._point_id(event_id) for event_id in event_ids], "with_payload": True},
        )
        events: list[UnifiedEvent] = []
        for point in points:
            event = self._event_from_point(point, tenant)
            if event is not None:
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
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.post(
                    f"{self._qdrant_url}/collections/{self._collection}/{operation}",
                    json=payload,
                )
                response.raise_for_status()
                result = response.json().get("result", {})
        except httpx.HTTPError as exc:
            raise ComponentUnavailableError(f"Qdrant 请求失败: {exc}") from exc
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

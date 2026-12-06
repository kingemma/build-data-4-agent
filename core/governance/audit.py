"""每次 MCP 调用写 OTel span 与审计记录，含身份、工具、参数摘要、provenance、耗时。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SpanExporter, SimpleSpanProcessor
from sqlalchemy import Column, DateTime, Integer, String, Text, insert, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import StaticPool

TRACER_NAME = "domain-data-platform.context-gateway"


class Base(DeclarativeBase):
    pass


class AuditRecord(Base):
    __tablename__ = "audit_log"

    id: Any = Column(Integer, primary_key=True, autoincrement=True)
    occurred_at: Any = Column(DateTime(timezone=True), nullable=False)
    subject: Any = Column(String(256), nullable=False)
    tenant: Any = Column(String(256), nullable=False)
    tool: Any = Column(String(128), nullable=False)
    param_summary: Any = Column(Text, nullable=False)
    decision: Any = Column(String(16), nullable=False)
    reason: Any = Column(Text, nullable=False, default="")
    provenance_ids: Any = Column(Text, nullable=False, default="[]")
    duration_ms: Any = Column(Integer, nullable=False, default=0)


def configure_otel(exporter: SpanExporter | None = None) -> TracerProvider:
    """配置 OTel provider；未传 exporter 时只创建 provider 不输出。"""
    provider = TracerProvider()
    if exporter is not None:
        provider.add_span_processor(SimpleSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    return provider


def configure_production_otel(endpoint: str) -> TracerProvider:
    """生产 OTel：使用 OTLP gRPC exporter 输出到 collector。"""
    from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter

    return configure_otel(OTLPSpanExporter(endpoint=endpoint))


class AuditTrail:
    def __init__(self, database_url: str = "sqlite+aiosqlite:///:memory:") -> None:
        kwargs: dict[str, Any] = {}
        if ":memory:" in database_url:
            kwargs = {
                "poolclass": StaticPool,
                "connect_args": {"check_same_thread": False},
            }
        self._engine: AsyncEngine = create_async_engine(database_url, **kwargs)
        self._sessions = async_sessionmaker(self._engine, expire_on_commit=False)
        self._tracer = trace.get_tracer(TRACER_NAME)

    async def initialize(self) -> None:
        async with self._engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    async def close(self) -> None:
        await self._engine.dispose()

    def start_span(self, tool: str, *, subject: str, tenant: str, param_summary: dict[str, Any]):
        span = self._tracer.start_as_current_span(
            f"mcp.{tool}",
            attributes={
                "mcp.tool": tool,
                "identity.subject": subject,
                "identity.tenant": tenant,
                "mcp.param_summary": json.dumps(param_summary, ensure_ascii=False)[:1024],
            },
            record_exception=True,
        )
        return span

    async def record(
        self,
        *,
        subject: str,
        tenant: str,
        tool: str,
        param_summary: dict[str, Any],
        decision: str,
        reason: str,
        provenance_ids: list[str],
        duration_ms: int,
    ) -> None:
        async with self._sessions() as session:
            await session.execute(
                insert(AuditRecord).values(
                    occurred_at=datetime.now(timezone.utc),
                    subject=subject,
                    tenant=tenant,
                    tool=tool,
                    param_summary=json.dumps(param_summary, ensure_ascii=False)[:2048],
                    decision=decision,
                    reason=reason[:2048],
                    provenance_ids=json.dumps(provenance_ids),
                    duration_ms=duration_ms,
                )
            )
            await session.commit()

    async def query(self, *, tenant: str | None = None) -> list[dict[str, Any]]:
        statement = select(AuditRecord).order_by(AuditRecord.id)
        if tenant is not None:
            statement = statement.where(AuditRecord.tenant == tenant)
        async with self._sessions() as session:
            rows = (await session.scalars(statement)).all()
        return [
            {
                "id": row.id,
                "occurred_at": row.occurred_at.isoformat(),
                "subject": row.subject,
                "tenant": row.tenant,
                "tool": row.tool,
                "param_summary": row.param_summary,
                "decision": row.decision,
                "reason": row.reason,
                "provenance_ids": row.provenance_ids,
                "duration_ms": row.duration_ms,
            }
            for row in rows
        ]

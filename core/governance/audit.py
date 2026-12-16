"""每次 MCP 调用写 OTel span 与审计记录，含身份、工具、参数摘要、provenance、耗时。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SimpleSpanProcessor,
    SpanExporter,
)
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
DEFAULT_OTEL_SERVICE_NAME = "domain-data-platform"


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


def configure_otel(
    exporter: SpanExporter | None = None,
    *,
    service_name: str = DEFAULT_OTEL_SERVICE_NAME,
    batch: bool = False,
) -> TracerProvider:
    """配置 OTel provider；未传 exporter 时只创建 provider 不输出。"""
    provider = TracerProvider(
        resource=Resource.create({"service.name": service_name})
    )
    if exporter is not None:
        processor = (
            BatchSpanProcessor(exporter) if batch else SimpleSpanProcessor(exporter)
        )
        provider.add_span_processor(processor)
    trace.set_tracer_provider(provider)
    return provider


def configure_production_otel(
    endpoint: str,
    *,
    service_name: str = DEFAULT_OTEL_SERVICE_NAME,
    batch: bool = True,
) -> TracerProvider:
    """生产 OTel：使用 OTLP gRPC exporter 输出到 collector。"""
    from core.errors import ComponentUnavailableError

    try:
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import (
            OTLPSpanExporter,
        )
    except ImportError as exc:  # pragma: no cover - 缺 SDK 时 fail-closed
        raise ComponentUnavailableError(
            "缺少 OTLP 导出器 SDK: opentelemetry.exporter.otlp.proto.grpc"
        ) from exc
    cleaned = endpoint.strip()
    if not cleaned:
        raise ComponentUnavailableError("OTEL_EXPORTER_OTLP_ENDPOINT 不能为空")
    insecure = cleaned.startswith("http://")
    exporter = OTLPSpanExporter(endpoint=cleaned, insecure=insecure)
    return configure_otel(exporter, service_name=service_name, batch=batch)


def configure_otel_from_env(
    endpoint: str | None,
    *,
    service_name: str = DEFAULT_OTEL_SERVICE_NAME,
    batch: bool = True,
) -> TracerProvider | None:
    """按配置启用 OTLP 导出；未配置 endpoint 时返回 None（不改变默认 provider）。

    开发与生产均适用：容器 compose 默认注入 OTEL_EXPORTER_OTLP_ENDPOINT，
    使本地全栈也能把 MCP span 真实导出到 otel-collector。
    """
    if endpoint is None or not str(endpoint).strip():
        return None
    return configure_production_otel(
        str(endpoint), service_name=service_name, batch=batch
    )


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

"""按环境装配运行时组件；生产缺组件时启动失败，不做静默降级。"""

from __future__ import annotations

from dataclasses import dataclass

from core.governance.audit import AuditTrail, configure_production_otel
from core.governance.trace_feedback import TraceStore
from core.infra.adapters import KafkaEventStore, MinioPayloadStore, PersistentTraceStore
from core.infra.artifacts import verify_runtime_artifacts
from core.infra.config import RuntimeConfig
from core.normalization.event_store import EventStore, InMemoryEventStore
from core.semantic_layer.payload_store import InMemoryPayloadStore, PayloadStore


@dataclass(frozen=True)
class RuntimeComponents:
    event_store: EventStore
    payload_store: PayloadStore
    trace_store: TraceStore
    audit: AuditTrail
    config: RuntimeConfig


def build_runtime_components(config: RuntimeConfig | None = None) -> RuntimeComponents:
    """开发环境返回内存实现；生产环境使用 PRD 指定组件并前置校验。"""
    config = config or RuntimeConfig.from_env()
    if not config.is_production:
        if config.data_dir:
            from pathlib import Path

            from core.infra.adapters import PersistentTraceStore
            from core.normalization.event_store import FileEventStore
            from core.semantic_layer.payload_store import FilePayloadStore

            directory = Path(config.data_dir)
            directory.mkdir(parents=True, exist_ok=True)
            database_url = f"sqlite+aiosqlite:///{directory / 'audit.db'}"
            return RuntimeComponents(
                event_store=FileEventStore(directory / "events.db"),
                payload_store=FilePayloadStore(directory),
                trace_store=PersistentTraceStore(database_url),
                audit=AuditTrail(database_url),
                config=config,
            )
        return RuntimeComponents(
            event_store=InMemoryEventStore(),
            payload_store=InMemoryPayloadStore(),
            trace_store=_in_memory_trace_store(),
            audit=AuditTrail(config.audit_database_url),
            config=config,
        )

    verify_runtime_artifacts(config)
    config.validate()
    assert config.kafka_bootstrap is not None
    assert config.minio_endpoint is not None
    assert config.minio_access_key is not None
    assert config.minio_secret_key is not None
    assert config.qdrant_url is not None
    configure_production_otel(config.otel_endpoint or "")
    return RuntimeComponents(
        event_store=KafkaEventStore(
            config.kafka_bootstrap, config.kafka_topic, config.qdrant_url
        ),
        payload_store=MinioPayloadStore(
            config.minio_endpoint,
            config.minio_access_key,
            config.minio_secret_key,
            secure=config.minio_secure,
        ),
        trace_store=PersistentTraceStore(config.audit_database_url),
        audit=AuditTrail(config.audit_database_url),
        config=config,
    )


def _in_memory_trace_store() -> TraceStore:
    from core.governance.trace_feedback import InMemoryTraceStore

    return InMemoryTraceStore()

"""按环境装配运行时组件；生产缺组件时启动失败，不做静默降级。"""

from __future__ import annotations

from dataclasses import dataclass

from core.governance.audit import AuditTrail, configure_otel_from_env
from core.governance.trace_feedback import TraceStore
from core.infra.adapters import KafkaEventStore, MinioPayloadStore, PersistentTraceStore
from core.infra.artifacts import verify_runtime_artifacts
from core.infra.config import RuntimeConfig
from core.infra.paths import default_data_dir
from core.normalization.event_store import EventStore
from core.semantic_layer.payload_store import PayloadStore


@dataclass(frozen=True)
class RuntimeComponents:
    event_store: EventStore
    payload_store: PayloadStore
    trace_store: TraceStore
    audit: AuditTrail
    config: RuntimeConfig


def build_runtime_components(config: RuntimeConfig | None = None) -> RuntimeComponents:
    """开发态默认使用持久化文件存储；生产环境使用 PRD 指定组件并前置校验。"""
    config = config or RuntimeConfig.from_env()
    if not config.is_production:
        from pathlib import Path

        from core.normalization.event_store import FileEventStore
        from core.semantic_layer.payload_store import FilePayloadStore

        directory = Path(config.data_dir) if config.data_dir else default_data_dir()
        directory.mkdir(parents=True, exist_ok=True)
        database_url = (
            config.audit_database_url
            if config.audit_database_url and ":memory:" not in config.audit_database_url
            else f"sqlite+aiosqlite:///{(directory / 'audit.db').as_posix()}"
        )
        configure_otel_from_env(
            config.otel_endpoint,
            service_name="domain-data-platform.admin-api",
            batch=True,
        )
        return RuntimeComponents(
            event_store=FileEventStore(directory / "events.db"),
            payload_store=FilePayloadStore(directory),
            trace_store=PersistentTraceStore(database_url),
            audit=AuditTrail(database_url),
            config=config,
        )

    verify_runtime_artifacts(config)
    config.validate()
    assert config.kafka_bootstrap is not None
    assert config.minio_endpoint is not None
    assert config.minio_access_key is not None
    assert config.minio_secret_key is not None
    assert config.qdrant_url is not None
    from core.retrieval.runtime import retrieval_runtime_from_config

    retrieval_runtime = retrieval_runtime_from_config(config)
    configure_otel_from_env(
        config.otel_endpoint,
        service_name="domain-data-platform.admin-api",
        batch=True,
    )
    return RuntimeComponents(
        event_store=KafkaEventStore(
            config.kafka_bootstrap,
            config.kafka_topic,
            config.qdrant_url,
            embedding_provider=retrieval_runtime.embedding_provider,
            reranker=retrieval_runtime.reranker,
            retrieval_config=retrieval_runtime.config,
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

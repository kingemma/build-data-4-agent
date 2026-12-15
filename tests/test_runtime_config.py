"""运行时配置：开发默认持久化，生产缺配置/组件时 fail-closed。"""

from __future__ import annotations

import pytest

from core.errors import ComponentUnavailableError
from core.infra.adapters import PersistentTraceStore
from core.infra.config import ConfigReloader, RuntimeConfig, runtime_fingerprint
from core.infra.factory import build_runtime_components
from core.normalization.event_store import FileEventStore
from core.semantic_layer.payload_store import FilePayloadStore


def test_reload_reports_runtime_rebuild_fields(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("PLATFORM_ENV", raising=False)
    monkeypatch.setenv("PLATFORM_KAFKA_TOPIC", "domain.events.v1")
    reloader = ConfigReloader()
    assert runtime_fingerprint(reloader.current)["kafka_topic"] == "domain.events.v1"

    monkeypatch.setenv("PLATFORM_KAFKA_TOPIC", "domain.events.v2")
    candidate, changed = reloader.reload()
    assert candidate.kafka_topic == "domain.events.v2"
    assert changed == ["kafka_topic"]
    assert reloader.current.kafka_topic == "domain.events.v2"


def test_production_reload_fails_closed(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PLATFORM_ENV", "production")
    for name in (
        "PLATFORM_AUDIT_DATABASE_URL", "PLATFORM_KAFKA_BOOTSTRAP",
        "PLATFORM_MINIO_ENDPOINT", "PLATFORM_MINIO_ACCESS_KEY",
        "PLATFORM_MINIO_SECRET_KEY", "PLATFORM_QDRANT_URL",
        "PLATFORM_GRAPHITI_URL", "OTEL_EXPORTER_OTLP_ENDPOINT",
        "PLATFORM_OIDC_ISSUER", "PLATFORM_OIDC_AUDIENCE",
    ):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ComponentUnavailableError, match="缺少必需配置"):
        ConfigReloader(RuntimeConfig(environment="development")).reload()


def test_development_runtime_uses_persistent_stores(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("PLATFORM_ENV", raising=False)
    runtime = build_runtime_components(RuntimeConfig.from_env())
    assert isinstance(runtime.event_store, FileEventStore)
    assert isinstance(runtime.payload_store, FilePayloadStore)
    assert isinstance(runtime.trace_store, PersistentTraceStore)
    assert not runtime.config.is_production


def test_production_requires_all_components(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PLATFORM_ENV", "production")
    for name in (
        "PLATFORM_AUDIT_DATABASE_URL", "PLATFORM_KAFKA_BOOTSTRAP",
        "PLATFORM_MINIO_ENDPOINT", "PLATFORM_MINIO_ACCESS_KEY",
        "PLATFORM_MINIO_SECRET_KEY", "PLATFORM_QDRANT_URL",
        "PLATFORM_GRAPHITI_URL", "OTEL_EXPORTER_OTLP_ENDPOINT",
        "PLATFORM_OIDC_ISSUER", "PLATFORM_OIDC_AUDIENCE",
    ):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ComponentUnavailableError, match="缺少必需配置"):
        RuntimeConfig.from_env().validate()


def test_production_fails_when_sdk_missing(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PLATFORM_ENV", "production")
    monkeypatch.setenv("PLATFORM_AUDIT_DATABASE_URL", "sqlite+aiosqlite:///audit.db")
    monkeypatch.setenv("PLATFORM_KAFKA_BOOTSTRAP", "kafka://127.0.0.1:9092")
    monkeypatch.setenv("PLATFORM_MINIO_ENDPOINT", "127.0.0.1:9000")
    monkeypatch.setenv("PLATFORM_MINIO_ACCESS_KEY", "minio")
    monkeypatch.setenv("PLATFORM_MINIO_SECRET_KEY", "minio-secret")
    monkeypatch.setenv("PLATFORM_QDRANT_URL", "http://127.0.0.1:6333")
    monkeypatch.setenv("PLATFORM_GRAPHITI_URL", "http://127.0.0.1:8001")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:4317")
    monkeypatch.setenv("PLATFORM_OIDC_ISSUER", "https://issuer.example.com")
    monkeypatch.setenv("PLATFORM_OIDC_AUDIENCE", "domain-platform")
    monkeypatch.setattr(
        "core.infra.config.module_available",
        lambda name: name != "aiokafka",
    )
    with pytest.raises(ComponentUnavailableError, match="缺少本地组件 SDK"):
        RuntimeConfig.from_env().validate()


def test_production_rejects_noncompliant_manifest(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PLATFORM_ENV", "production")
    with pytest.raises(ComponentUnavailableError, match="生产启动制品校验失败"):
        build_runtime_components(RuntimeConfig.from_env())

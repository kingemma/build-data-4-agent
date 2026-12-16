"""运行时配置与生产组件前置校验。生产缺失组件时 fail-closed。"""

from __future__ import annotations

import importlib.util
import os
from dataclasses import asdict, dataclass
from typing import Any

from core.errors import ComponentUnavailableError
from core.infra import env_keys


def module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


@dataclass(frozen=True)
class RuntimeConfig:
    environment: str = "development"
    audit_database_url: str = "sqlite+aiosqlite:///:memory:"
    data_dir: str | None = None
    kafka_bootstrap: str | None = None
    kafka_topic: str = "domain.events"
    minio_endpoint: str | None = None
    minio_access_key: str | None = None
    minio_secret_key: str | None = None
    minio_secure: bool = False
    qdrant_url: str | None = None
    graphiti_url: str | None = None
    otel_endpoint: str | None = None
    oidc_issuer: str | None = None
    oidc_audience: str | None = None
    embedding_url: str | None = None
    embedding_model: str | None = None
    rerank_url: str | None = None
    rerank_model: str | None = None
    video_backend: str = "baseline"
    cua_backend: str = "baseline"

    @classmethod
    def from_env(cls) -> "RuntimeConfig":
        return cls(
            environment=os.getenv(env_keys.ENV, "development"),
            audit_database_url=os.getenv(env_keys.AUDIT_DATABASE_URL, "sqlite+aiosqlite:///:memory:"),
            data_dir=os.getenv(env_keys.DATA_DIR),
            kafka_bootstrap=os.getenv(env_keys.KAFKA_BOOTSTRAP),
            kafka_topic=os.getenv(env_keys.KAFKA_TOPIC, "domain.events"),
            minio_endpoint=os.getenv(env_keys.MINIO_ENDPOINT),
            minio_access_key=os.getenv(env_keys.MINIO_ACCESS_KEY),
            minio_secret_key=os.getenv(env_keys.MINIO_SECRET_KEY),
            minio_secure=os.getenv(env_keys.MINIO_SECURE, "false").lower() == "true",
            qdrant_url=os.getenv(env_keys.QDRANT_URL),
            graphiti_url=os.getenv(env_keys.GRAPHITI_URL),
            otel_endpoint=os.getenv(env_keys.OTEL_EXPORTER_OTLP_ENDPOINT),
            oidc_issuer=os.getenv(env_keys.OIDC_ISSUER),
            oidc_audience=os.getenv(env_keys.OIDC_AUDIENCE),
            embedding_url=os.getenv(env_keys.EMBEDDING_URL),
            embedding_model=os.getenv(env_keys.EMBEDDING_MODEL),
            rerank_url=os.getenv(env_keys.RERANK_URL),
            rerank_model=os.getenv(env_keys.RERANK_MODEL),
            video_backend=os.getenv(env_keys.VIDEO_BACKEND, "baseline"),
            cua_backend=os.getenv(env_keys.CUA_BACKEND, "baseline"),
        )

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    def validate(self) -> None:
        """生产环境必须显式配置全部 PRD 组件，且本地 SDK 可用。"""
        if not self.is_production:
            return
        required = {
            "PLATFORM_AUDIT_DATABASE_URL": (
                not self.audit_database_url or ":memory:" in self.audit_database_url
            ),
            "PLATFORM_KAFKA_BOOTSTRAP": not self.kafka_bootstrap,
            "PLATFORM_MINIO_ENDPOINT": not self.minio_endpoint,
            "PLATFORM_MINIO_ACCESS_KEY": not self.minio_access_key,
            "PLATFORM_MINIO_SECRET_KEY": not self.minio_secret_key,
            "PLATFORM_QDRANT_URL": not self.qdrant_url,
            "PLATFORM_GRAPHITI_URL": not self.graphiti_url,
            "OTEL_EXPORTER_OTLP_ENDPOINT": not self.otel_endpoint,
            "PLATFORM_OIDC_ISSUER": not self.oidc_issuer,
            "PLATFORM_OIDC_AUDIENCE": not self.oidc_audience,
        }
        missing = sorted(name for name, invalid in required.items() if invalid)
        if missing:
            raise ComponentUnavailableError(
                "生产环境缺少必需配置: " + ", ".join(missing)
            )
        missing_sdk = sorted(
            name
            for name in (
                "aiokafka", "minio", "graphiti_core",
                "opentelemetry.exporter.otlp.proto.grpc",
            )
            if not module_available(name)
        )
        if missing_sdk:
            raise ComponentUnavailableError(
                "生产环境缺少本地组件 SDK: " + ", ".join(missing_sdk)
            )


class ConfigReloader:
    """从环境重新读取配置并报告变化；连接参数变化需要重建运行时组件。"""

    REBUILD_FIELDS = frozenset({
        "environment", "audit_database_url", "data_dir", "kafka_bootstrap", "kafka_topic",
        "minio_endpoint", "minio_access_key", "minio_secret_key", "minio_secure",
        "qdrant_url", "graphiti_url", "otel_endpoint",
        "embedding_url", "embedding_model", "rerank_url", "rerank_model",
        "video_backend", "cua_backend",
    })

    def __init__(self, config: RuntimeConfig | None = None) -> None:
        self.current = config or RuntimeConfig.from_env()

    def reload(self) -> tuple[RuntimeConfig, list[str]]:
        """重新读取环境；返回新配置与需重建的字段名。生产配置无效则 fail-closed。"""
        candidate = RuntimeConfig.from_env()
        if candidate.is_production:
            candidate.validate()
        changed = [
            field for field in self.REBUILD_FIELDS
            if asdict(self.current).get(field) != asdict(candidate).get(field)
        ]
        self.current = candidate
        return candidate, changed


def runtime_fingerprint(config: RuntimeConfig) -> dict[str, Any]:
    """返回用于比较运行时是否需要重建的配置摘要。"""
    return {field: getattr(config, field) for field in ConfigReloader.REBUILD_FIELDS}
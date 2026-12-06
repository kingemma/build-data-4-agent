"""运行时配置与生产组件前置校验。生产缺失组件时 fail-closed。"""

from __future__ import annotations

import importlib.util
import os
from dataclasses import asdict, dataclass
from typing import Any

from core.errors import ComponentUnavailableError


def module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


@dataclass(frozen=True)
class RuntimeConfig:
    environment: str = "development"
    audit_database_url: str = "sqlite+aiosqlite:///:memory:"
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

    @classmethod
    def from_env(cls) -> "RuntimeConfig":
        return cls(
            environment=os.getenv("PLATFORM_ENV", "development"),
            audit_database_url=os.getenv(
                "PLATFORM_AUDIT_DATABASE_URL", "sqlite+aiosqlite:///:memory:"
            ),
            kafka_bootstrap=os.getenv("PLATFORM_KAFKA_BOOTSTRAP"),
            kafka_topic=os.getenv("PLATFORM_KAFKA_TOPIC", "domain.events"),
            minio_endpoint=os.getenv("PLATFORM_MINIO_ENDPOINT"),
            minio_access_key=os.getenv("PLATFORM_MINIO_ACCESS_KEY"),
            minio_secret_key=os.getenv("PLATFORM_MINIO_SECRET_KEY"),
            minio_secure=os.getenv("PLATFORM_MINIO_SECURE", "false").lower() == "true",
            qdrant_url=os.getenv("PLATFORM_QDRANT_URL"),
            graphiti_url=os.getenv("PLATFORM_GRAPHITI_URL"),
            otel_endpoint=os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT"),
            oidc_issuer=os.getenv("PLATFORM_OIDC_ISSUER"),
            oidc_audience=os.getenv("PLATFORM_OIDC_AUDIENCE"),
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
        "environment", "audit_database_url", "kafka_bootstrap", "kafka_topic",
        "minio_endpoint", "minio_access_key", "minio_secret_key", "minio_secure",
        "qdrant_url", "graphiti_url", "otel_endpoint",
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

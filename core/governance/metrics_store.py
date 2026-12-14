"""评测指标持久化存储。

评测运行器（独立进程）写入观测，Admin API（另一进程）读取同一份数据，
因此默认使用 SQLite 文件而非进程内列表。路径由 PLATFORM_METRICS_DB 指定。
"""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, Field

from core.infra import env_keys

METRIC_NAMES = (
    "business_qa_accuracy",
    "timeseries_anomaly_recall",
    "video_key_event_coverage",
    "trajectory_reduction_accuracy",
    "permission_block_rate",
)

DEFAULT_METRICS_DB = ".runtime/metrics.sqlite3"


class MetricObservation(BaseModel):
    name: str
    milestone: str
    value: float = Field(ge=0, le=1)
    observed_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    detail: str = ""


class MetricsStore(Protocol):
    def record(self, observation: MetricObservation) -> None: ...

    def all(self) -> list[MetricObservation]: ...


class InMemoryMetricsStore:
    """仅用于单进程测试；跨进程场景必须使用 SqliteMetricsStore。"""

    def __init__(self) -> None:
        self._observations: list[MetricObservation] = []

    def record(self, observation: MetricObservation) -> None:
        self._observations.append(observation)

    def all(self) -> list[MetricObservation]:
        return list(self._observations)


class SqliteMetricsStore:
    """文件型 SQLite 观测存储；多个实例/进程指向同一文件即共享数据。"""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self._path) as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS metric_observations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    milestone TEXT NOT NULL,
                    value REAL NOT NULL,
                    observed_at TEXT NOT NULL,
                    detail TEXT NOT NULL DEFAULT ''
                )
                """
            )

    def record(self, observation: MetricObservation) -> None:
        with sqlite3.connect(self._path) as connection:
            connection.execute(
                """
                INSERT INTO metric_observations (name, milestone, value, observed_at, detail)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    observation.name,
                    observation.milestone,
                    observation.value,
                    observation.observed_at.isoformat(),
                    observation.detail,
                ),
            )

    def all(self) -> list[MetricObservation]:
        with sqlite3.connect(self._path) as connection:
            rows = connection.execute(
                """
                SELECT name, milestone, value, observed_at, detail
                FROM metric_observations ORDER BY id
                """
            ).fetchall()
        return [
            MetricObservation(
                name=row[0],
                milestone=row[1],
                value=row[2],
                observed_at=datetime.fromisoformat(row[3]),
                detail=row[4],
            )
            for row in rows
        ]


def metrics_store_from_env() -> MetricsStore:
    """按环境构造观测存储；默认落到仓库内 .runtime 文件，可用环境变量覆盖。"""
    path = os.getenv(env_keys.METRICS_DB, DEFAULT_METRICS_DB)
    return SqliteMetricsStore(path)


class MetricsRegistry:
    """五项评测指标汇总；存储可注入，默认内存以保持单测隔离。"""

    def __init__(self, store: MetricsStore | None = None) -> None:
        self._store: MetricsStore = store or InMemoryMetricsStore()

    def record(self, observation: MetricObservation) -> None:
        if observation.name not in METRIC_NAMES:
            raise ValueError(f"未知评测指标: {observation.name}")
        self._store.record(observation)

    def summary(self) -> dict[str, Any]:
        observations = self._store.all()
        latest: dict[str, MetricObservation] = {}
        for observation in observations:
            latest[observation.name] = observation
        return {
            "metrics": [
                {
                    "name": name,
                    "value": latest[name].value if name in latest else None,
                    "milestone": latest[name].milestone if name in latest else None,
                    "detail": latest[name].detail if name in latest else "",
                }
                for name in METRIC_NAMES
            ],
            "observation_count": len(observations),
        }
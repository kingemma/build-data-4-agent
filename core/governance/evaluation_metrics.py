"""§9.3 五项评测指标汇总。每个里程碑运行器写入观测值，此处统一聚合。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field

METRIC_NAMES = (
    "business_qa_accuracy",
    "timeseries_anomaly_recall",
    "video_key_event_coverage",
    "trajectory_reduction_accuracy",
    "permission_block_rate",
)


class MetricObservation(BaseModel):
    name: str
    milestone: str
    value: float = Field(ge=0, le=1)
    observed_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    detail: str = ""


class MetricsRegistry:
    def __init__(self) -> None:
        self._observations: list[MetricObservation] = []

    def record(self, observation: MetricObservation) -> None:
        if observation.name not in METRIC_NAMES:
            raise ValueError(f"未知评测指标: {observation.name}")
        self._observations.append(observation)

    def summary(self) -> dict[str, Any]:
        latest: dict[str, MetricObservation] = {}
        for observation in self._observations:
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
            "observation_count": len(self._observations),
        }

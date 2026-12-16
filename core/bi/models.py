"""BI 问数与钻取：问题记录、钻取链与仪表盘模型。"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from typing import Any

from pydantic import Field, field_validator, model_validator

from core.models import StrictModel, new_ulid

_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def new_id(prefix: str) -> str:
    return f"{prefix}-{new_ulid()}"


class BiChartType(StrEnum):
    TABLE = "table"
    BAR = "bar"
    LINE = "line"
    PIE = "pie"
    KPI = "kpi"


class BiFilter(StrictModel):
    dimension: str = Field(min_length=1)
    value: str = Field(min_length=1)


class BiWidget(StrictModel):
    widget_id: str = Field(pattern=_ID_PATTERN)
    title: str = Field(min_length=1, max_length=200)
    question: str = Field(min_length=1, max_length=2000)
    dimensions: list[str] = Field(default_factory=list)
    filters: list[BiFilter] = Field(default_factory=list)
    as_of: str | None = None
    chart_type: BiChartType = BiChartType.TABLE
    limit: int | None = Field(default=None, ge=1, le=1000)

    @field_validator("dimensions")
    @classmethod
    def _unique_dimensions(cls, value: list[str]) -> list[str]:
        cleaned = [item.strip() for item in value if item and item.strip()]
        if len(set(cleaned)) != len(cleaned):
            raise ValueError("widget dimensions 不允许重复")
        return cleaned


class BiDashboard(StrictModel):
    dashboard_id: str = Field(pattern=_ID_PATTERN)
    tenant: str = Field(min_length=1)
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    owner: str = Field(default="owner", min_length=1)
    widgets: list[BiWidget] = Field(min_length=1, max_length=30)
    revision: int = Field(default=1, ge=1)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @field_validator("widgets")
    @classmethod
    def _unique_widgets(cls, value: list[BiWidget]) -> list[BiWidget]:
        ids = [widget.widget_id for widget in value]
        if len(set(ids)) != len(ids):
            raise ValueError("dashboard widgets 的 widget_id 不允许重复")
        return value

    @model_validator(mode="after")
    def _timestamps_ordered(self) -> "BiDashboard":
        if self.updated_at < self.created_at:
            raise ValueError("updated_at 不能早于 created_at")
        return self


class BiQueryRecord(StrictModel):
    query_id: str = Field(pattern=_ID_PATTERN)
    tenant: str = Field(min_length=1)
    subject: str = Field(min_length=1)
    question: str = Field(min_length=1)
    plan_id: str
    plan_hash: str
    metric_urn: str
    dimensions: list[str] = Field(default_factory=list)
    filters: list[BiFilter] = Field(default_factory=list)
    as_of: str
    chart_type: BiChartType = BiChartType.TABLE
    rows: list[dict[str, Any]] = Field(default_factory=list)
    provenance_ids: list[str] = Field(default_factory=list)
    masked_columns: list[str] = Field(default_factory=list)
    parent_query_id: str | None = None
    drill_dimension: str | None = None
    created_at: datetime = Field(default_factory=utc_now)

"""语义定义模型。字段与 semantics/*.yaml 一一对应。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class EntityDefinition(BaseModel):
    entity_type: str
    display_name: str
    id_field: str
    description: str = ""


class MetricDefinition(BaseModel):
    metric_urn: str = Field(pattern=r"^urn:metric:[a-z0-9_]+:v[0-9]+$")
    kind: Literal["core", "system"]
    display_name: str
    aliases: list[str] = Field(default_factory=list)
    entity_type: str
    aggregation: Literal["count", "sum", "rate"]
    field: str
    unit: str
    confidence: float = Field(ge=0, le=1)
    claim_template: str


class FieldMapping(BaseModel):
    metric_urn: str
    source_schema: str
    source_field: str
    entity_type: str
    transform: Literal["count", "sum", "rate"]
    confidence: float = Field(ge=0, le=1)
    valid_from: datetime
    asset_ref: str | None = None

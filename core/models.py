"""契约对应的 Pydantic 模型。字段与 contracts/*.schema.json 一一对应。"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator
from ulid import ULID


def new_ulid() -> str:
    """生成契约要求的 26 位 ULID。"""
    return str(ULID())


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class EntityRef(StrictModel):
    type: str = Field(min_length=1)
    id: str = Field(min_length=1)


class SourceProvenance(StrictModel):
    adapter: str = Field(min_length=1)
    connector_version: str = Field(min_length=1)
    upstream_cursor: str = Field(min_length=1)


class ACL(StrictModel):
    tenant: str = Field(min_length=1)
    scopes: list[str] = Field(min_length=1)


class SourceType(StrEnum):
    BUSINESS_SYSTEM = "business_system"
    API = "api"
    TIMESERIES = "timeseries"
    VIDEO = "video"
    COMPUTER_USE = "computer_use"


class UnifiedEvent(StrictModel):
    event_id: str = Field(default_factory=new_ulid, pattern=r"^[0-9A-HJKMNP-TV-Z]{26}$")
    source_id: str = Field(min_length=1)
    source_type: SourceType
    event_time: datetime
    ingest_time: datetime
    entity_ref: EntityRef
    payload_schema: str = Field(min_length=1)
    payload_ref: str = Field(min_length=1)
    semantic_tags: list[str] = Field(default_factory=list)
    provenance: SourceProvenance
    acl: ACL

    @model_validator(mode="after")
    def validate_timeline(self) -> UnifiedEvent:
        """双时间轴强制：获知时间不得早于事实发生时间；两者都必须带时区。"""
        if self.event_time.tzinfo is None or self.ingest_time.tzinfo is None:
            raise ValueError("event_time 与 ingest_time 必须为带时区的 UTC 时间")
        if self.ingest_time < self.event_time:
            raise ValueError("ingest_time 不得早于 event_time")
        return self


class Fact(StrictModel):
    fact_id: str = Field(default_factory=new_ulid, min_length=1)
    claim: str = Field(min_length=1)
    value: float | None = None
    metric_urn: str = Field(pattern=r"^urn:metric:[a-z0-9_]+:v[0-9]+$")
    valid_from: datetime
    valid_to: datetime
    provenance: list[str] = Field(min_length=1)
    confidence: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def validate_provenance(self) -> Fact:
        """没有出处的 fact 不允许返回给 Agent。"""
        if not self.provenance or any(not item for item in self.provenance):
            raise ValueError("fact 必须带非空 provenance")
        if self.valid_to <= self.valid_from:
            raise ValueError("valid_to 必须晚于 valid_from")
        return self


class EvidenceModality(StrEnum):
    TIMESERIES_WINDOW = "timeseries_window"
    FRAME = "frame"
    TRAJECTORY = "trajectory"
    RECORD = "record"


class Evidence(StrictModel):
    modality: EvidenceModality
    ref: str = Field(min_length=1)
    time_range: tuple[datetime, datetime] | None = None
    timestamp: datetime | None = None


class Budget(StrictModel):
    token_limit: int = Field(gt=0)
    token_used: int = Field(ge=0)


class ContextPackage(StrictModel):
    package_id: str = Field(default_factory=new_ulid, pattern=r"^[0-9A-HJKMNP-TV-Z]{26}$")
    query_intent: str = Field(min_length=1)
    as_of: datetime
    facts: list[Fact]
    evidence: list[Evidence]
    budget: Budget
    acl: ACL
    trust_boundary: str = "untrusted_external_data"
    degraded: bool = False
    degraded_sources: list[str] = Field(default_factory=list)


class SamplingStrategy(StrictModel):
    name: str = Field(min_length=1)
    parameters: dict[str, Any] = Field(default_factory=dict)


class CompressedSegment(StrictModel):
    segment_id: str = Field(default_factory=new_ulid, pattern=r"^[0-9A-HJKMNP-TV-Z]{26}$")
    modality: str
    content: dict[str, Any]
    token_estimate: int = Field(ge=0)
    sampling_strategy: SamplingStrategy
    source_event_ids: list[str] = Field(default_factory=list)


class HealthStatus(StrEnum):
    OK = "ok"
    DEGRADED = "degraded"
    DOWN = "down"

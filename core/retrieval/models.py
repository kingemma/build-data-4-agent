"""检索数据模型：配置、文档、命中结果。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field, model_validator

from core.models import StrictModel


class EmbeddingSettings(StrictModel):
    provider: Literal["local_hash", "http"] = "local_hash"
    model: str = Field(min_length=1)
    dimension: int = Field(default=256, ge=8, le=4096)
    timeout_seconds: float = Field(default=5.0, gt=0, le=120)


class RerankSettings(StrictModel):
    provider: Literal["lexical", "http"] = "lexical"
    model: str = Field(min_length=1)
    timeout_seconds: float = Field(default=5.0, gt=0, le=120)


class HybridSettings(StrictModel):
    keyword_weight: float = Field(default=0.4, ge=0)
    vector_weight: float = Field(default=0.4, ge=0)
    rerank_weight: float = Field(default=0.2, ge=0)
    candidate_k: int = Field(default=50, ge=1, le=1000)
    top_k: int = Field(default=20, ge=1, le=200)
    min_vector_score: float = Field(default=0.25, ge=0, le=1)

    @model_validator(mode="after")
    def weights_must_be_positive(self) -> "HybridSettings":
        if self.keyword_weight + self.vector_weight + self.rerank_weight <= 0:
            raise ValueError("keyword_weight / vector_weight / rerank_weight 不能全为 0")
        return self


class RetrievalConfig(StrictModel):
    version: str = Field(min_length=1)
    description: str = ""
    embedding: EmbeddingSettings
    rerank: RerankSettings
    hybrid: HybridSettings


class RetrievalDocument(StrictModel):
    """可检索文档：由统一事件 + payload 文本构造，携带 ACL 元数据供前置过滤。"""

    doc_id: str = Field(min_length=1)
    tenant: str = Field(min_length=1)
    scopes: list[str] = Field(default_factory=list)
    text: str = ""
    source_id: str = ""
    source_type: str = ""
    entity_type: str = ""
    entity_id: str = ""
    semantic_tags: list[str] = Field(default_factory=list)
    event_time: datetime | None = None
    payload_ref: str = ""
    payload_schema: str = ""


class RetrievalHit(StrictModel):
    rank: int = Field(ge=1)
    doc_id: str
    tenant: str
    score: float
    keyword_score: float
    vector_score: float
    rerank_score: float
    source_id: str = ""
    source_type: str = ""
    entity_type: str = ""
    entity_id: str = ""
    semantic_tags: list[str] = Field(default_factory=list)
    event_time: datetime | None = None
    payload_ref: str = ""
    payload_schema: str = ""

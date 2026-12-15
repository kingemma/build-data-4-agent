"""统一资产目录模型：四类资产 + 三级命名空间 + ACL 继承。"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import ConfigDict, Field, model_validator

from core.models import StrictModel


class AssetKind(StrEnum):
    TABLE = "table"
    VOLUME = "volume"
    MODEL = "model"
    EXTERNAL = "external"


class Namespace(StrictModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True, populate_by_name=True)

    catalog: str = Field(min_length=1)
    schema_name: str = Field(min_length=1, alias="schema")
    asset: str = Field(min_length=1)

    @property
    def schema(self) -> str:
        return self.schema_name

    @classmethod
    def parse(cls, value: str) -> "Namespace":
        parts = value.strip().split(".")
        if len(parts) != 3 or any(not part for part in parts):
            raise ValueError(f"命名空间必须为 catalog.schema.asset: {value}")
        return cls(catalog=parts[0], schema_name=parts[1], asset=parts[2])

    def __str__(self) -> str:
        return f"{self.catalog}.{self.schema}.{self.asset}"

    @property
    def parent(self) -> str:
        return f"{self.catalog}.{self.schema}"


class AssetRecord(StrictModel):
    namespace: Namespace
    kind: AssetKind
    owner: str = Field(min_length=1)
    fields: dict[str, str] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    scopes: list[str] = Field(default_factory=list)
    source_ref: str = ""
    mirror_status: Literal["", "pending", "mirrored", "failed"] = ""
    mirrored_at: datetime | None = None

    @model_validator(mode="after")
    def external_requires_source(self) -> "AssetRecord":
        if self.kind == AssetKind.EXTERNAL and not self.source_ref:
            raise ValueError("external 资产必须提供 source_ref（免 ETL 镜像源）")
        return self

    @property
    def full_name(self) -> str:
        return str(self.namespace)
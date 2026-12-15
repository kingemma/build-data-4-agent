"""运行时数据策略：行过滤与列拒绝/脱敏，按 scope 即时读取。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from core.errors import ContractViolationError

DATA_POLICIES_PATH = Path(__file__).resolve().parent.parent.parent / "config" / "data_policies.yaml"


class RowRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: str = Field(min_length=1)
    allowed_values: list[str] = Field(min_length=1)


class ColumnRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    deny: list[str] = Field(default_factory=list)
    mask: list[str] = Field(default_factory=list)


class ScopePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rows: list[RowRule] = Field(default_factory=list)
    columns: dict[str, ColumnRule] = Field(default_factory=dict)
    deny_tags: list[str] = Field(default_factory=list)
    require_tags: list[str] = Field(default_factory=list)


class DataPolicyDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str = "1.0.0"
    policies: dict[str, ScopePolicy] = Field(default_factory=dict)


class DataPolicyStore:
    """文件型数据策略；缺失即 fail-closed，写入原子替换。"""

    def __init__(self, path: str | Path = DATA_POLICIES_PATH) -> None:
        self._path = Path(path)

    def load(self) -> dict[str, ScopePolicy]:
        if not self._path.exists():
            raise ContractViolationError(f"数据策略文件不存在: {self._path}")
        with self._path.open(encoding="utf-8") as handle:
            document = yaml.safe_load(handle)
        return DataPolicyDocument.model_validate(document).policies

    def replace(self, policies: dict[str, Any]) -> dict[str, ScopePolicy]:
        document = DataPolicyDocument.model_validate(
            {"version": "1.0.0", "policies": policies}
        )
        self._write(document.model_dump(mode="json"))
        return document.policies

    def _write(self, document: dict[str, Any]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._path.with_suffix(".yaml.tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            yaml.safe_dump(document, handle, allow_unicode=True, sort_keys=False)
        os.replace(temporary, self._path)

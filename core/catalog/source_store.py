"""数据源注册持久化：按 tenant 隔离，文件原子替换。"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

SOURCE_TYPES = {"business_system", "timeseries", "video", "computer_use"}
HEALTH_STATES = {"ok", "degraded", "down", "unknown"}


class SourceRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    tenant: str = Field(min_length=1)
    type: str = "business_system"
    health: str = "unknown"


class SourceStore:
    """文件型数据源注册表；不存在时初始化为空集合，写入原子落盘。"""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if not self._path.exists():
            self._write({"sources": []})

    def _read(self) -> list[dict[str, Any]]:
        with self._path.open(encoding="utf-8") as handle:
            document = json.load(handle)
        return list(document.get("sources", []))

    def _write(self, document: dict[str, Any]) -> None:
        temporary = self._path.with_suffix(".json.tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(document, handle, ensure_ascii=False)
        os.replace(temporary, self._path)

    def list(self, *, tenant: str) -> list[SourceRecord]:
        return [
            SourceRecord.model_validate(item)
            for item in self._read()
            if item.get("tenant") == tenant
        ]

    def get(self, source_id: str, *, tenant: str) -> SourceRecord | None:
        for item in self._read():
            if item.get("id") == source_id and item.get("tenant") == tenant:
                return SourceRecord.model_validate(item)
        return None

    def create(
        self, *, source_id: str, tenant: str, source_type: str, health: str = "unknown"
    ) -> SourceRecord:
        if self.get(source_id, tenant=tenant) is not None:
            raise ValueError("数据源已存在")
        if source_type not in SOURCE_TYPES:
            raise ValueError(f"数据源类型无效: {source_type}")
        if health not in HEALTH_STATES:
            raise ValueError(f"健康状态无效: {health}")
        record = SourceRecord(
            id=source_id, tenant=tenant, type=source_type, health=health
        )
        document = self._read()
        document.append(record.model_dump(mode="json"))
        self._write({"sources": document})
        return record

    def update(
        self, source_id: str, *, tenant: str, patch: dict[str, Any]
    ) -> SourceRecord | None:
        document = self._read()
        for index, item in enumerate(document):
            if item.get("id") != source_id or item.get("tenant") != tenant:
                continue
            candidate = dict(item)
            for field in ("type", "health"):
                if field in patch:
                    candidate[field] = str(patch[field])
            try:
                record = SourceRecord.model_validate(candidate)
            except Exception as exc:  # noqa: BLE001 - 统一转成校验错误
                raise ValueError(str(exc)) from exc
            if record.type not in SOURCE_TYPES:
                raise ValueError(f"数据源类型无效: {record.type}")
            if record.health not in HEALTH_STATES:
                raise ValueError(f"健康状态无效: {record.health}")
            document[index] = record.model_dump(mode="json")
            self._write({"sources": document})
            return record
        return None

    def set_health(
        self, source_id: str, *, tenant: str, health: str
    ) -> SourceRecord | None:
        return self.update(source_id, tenant=tenant, patch={"health": health})

    def delete(self, source_id: str, *, tenant: str) -> bool:
        document = self._read()
        remaining = [
            item
            for item in document
            if not (item.get("id") == source_id and item.get("tenant") == tenant)
        ]
        if len(remaining) == len(document):
            return False
        self._write({"sources": remaining})
        return True

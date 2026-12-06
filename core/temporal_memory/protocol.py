"""bi-temporal 记录：valid_from/valid_to 是事实有效期，recorded_at 是系统获知时间。

与 Graphiti 的 bi-temporal 模型对齐：reference_time 对应 valid_from，
episode 入库时间对应 recorded_at。平台不另建时间语义。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


@dataclass(frozen=True)
class TemporalRecord:
    record_id: str
    tenant: str
    text: str
    entity_type: str
    entity_id: str
    valid_from: datetime
    valid_to: datetime
    recorded_at: datetime
    source_event_ids: list[str]


class TemporalMemory(Protocol):
    async def add(self, record: TemporalRecord) -> None: ...

    async def recall(
        self,
        *,
        tenant: str,
        query: str,
        valid_at: datetime | None = None,
        recorded_at: datetime | None = None,
        limit: int = 10,
    ) -> list[TemporalRecord]: ...

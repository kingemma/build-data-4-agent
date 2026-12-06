"""测试与本地运行用的 bi-temporal 后端，协议与 Graphiti 后端完全一致。"""

from __future__ import annotations

from datetime import datetime

from core.temporal_memory.protocol import TemporalMemory, TemporalRecord


class InMemoryTemporalMemory:
    def __init__(self) -> None:
        self._records: list[TemporalRecord] = []

    async def add(self, record: TemporalRecord) -> None:
        if not record.tenant:
            raise ValueError("tenant 不可为空")
        self._records.append(record)

    async def recall(
        self,
        *,
        tenant: str,
        query: str,
        valid_at: datetime | None = None,
        recorded_at: datetime | None = None,
        limit: int = 10,
    ) -> list[TemporalRecord]:
        lowered = query.strip().lower()
        matches = [
            record
            for record in self._records
            if record.tenant == tenant
            and (valid_at is None or record.valid_from <= valid_at <= record.valid_to)
            and (recorded_at is None or record.recorded_at <= recorded_at)
            and (
                not lowered
                or lowered in record.text.lower()
                or lowered in record.entity_id.lower()
            )
        ]
        matches.sort(key=lambda record: record.recorded_at, reverse=True)
        return matches[:limit]

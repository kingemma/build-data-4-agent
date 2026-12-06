"""Graphiti 生产后端。官方 API：graphiti-core，add_episode / search。

图数据库与 LLM 由外部配置；本模块不猜测 provider 细节。
tenant / recorded_at 过滤在本地注册表做 fail-closed 守卫，
时间语义本身仍由 Graphiti 的 bi-temporal 模型负责。
"""

from __future__ import annotations

from datetime import datetime

from core.errors import PlatformError
from core.temporal_memory.protocol import TemporalMemory, TemporalRecord


class GraphitiTemporalMemory:
    def __init__(self, client: object) -> None:
        self._client = client
        self._registry: dict[str, TemporalRecord] = {}

    async def add(self, record: TemporalRecord) -> None:
        try:
            from graphiti_core.nodes import EpisodeType
        except ImportError as exc:
            raise PlatformError(
                "未安装 graphiti-core，请安装可选依赖: uv sync --extra graphiti",
                code="GRAPHITI_NOT_INSTALLED",
            ) from exc

        name = f"{record.tenant}:{record.entity_type}:{record.entity_id}:{record.record_id}"
        await self._client.add_episode(
            name=name,
            episode_body=record.text,
            source_description="domain-data-platform",
            reference_time=record.valid_from,
            source=EpisodeType.message,
        )
        self._registry[name] = record

    async def recall(
        self,
        *,
        tenant: str,
        query: str,
        valid_at: datetime | None = None,
        recorded_at: datetime | None = None,
        limit: int = 10,
    ) -> list[TemporalRecord]:
        results = await self._client.search(query, num_results=limit)
        matches: list[TemporalRecord] = []
        for edge in results or []:
            name = str(getattr(edge, "name", "") or "")
            record = self._registry.get(name)
            if record is None or record.tenant != tenant:
                continue
            if valid_at is not None and not (record.valid_from <= valid_at <= record.valid_to):
                continue
            if recorded_at is not None and record.recorded_at > recorded_at:
                continue
            matches.append(record)
        return matches[:limit]

"""§9.2 轨迹回流：记录 Agent 调用，写入 bi-temporal 记忆并影响后续召回。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Protocol

from pydantic import BaseModel, Field

from core.contract_validation import validate
from core.models import new_ulid
from core.temporal_memory.protocol import TemporalMemory, TemporalRecord


class AgentTrace(BaseModel):
    trace_id: str = Field(default_factory=new_ulid, pattern=r"^[0-9A-HJKMNP-TV-Z]{26}$")
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    subject: str = Field(min_length=1)
    tenant: str = Field(min_length=1)
    tool: str = Field(min_length=1)
    params: dict[str, Any] = Field(default_factory=dict)
    fact_ids: list[str] = Field(default_factory=list)
    followup_behavior: str = ""
    outcome_score: float | None = Field(default=None, ge=0, le=1)
    injection_reasons: list[str] = Field(default_factory=list)


class TraceStore(Protocol):
    async def add(self, trace: AgentTrace) -> None: ...

    async def list(self, *, tenant: str, tool: str | None = None) -> list[AgentTrace]: ...


class InMemoryTraceStore:
    def __init__(self) -> None:
        self._traces: list[AgentTrace] = []

    async def add(self, trace: AgentTrace) -> None:
        self._traces.append(trace)

    async def list(self, *, tenant: str, tool: str | None = None) -> list[AgentTrace]:
        return [
            trace
            for trace in self._traces
            if trace.tenant == tenant and (tool is None or trace.tool == tool)
        ]


class TraceFeedbackLoop:
    def __init__(self, store: TraceStore, temporal_memory: TemporalMemory) -> None:
        self._store = store
        self._temporal_memory = temporal_memory

    async def initialize(self) -> None:
        initializer = getattr(self._store, "initialize", None)
        if initializer is not None:
            await initializer()

    async def record(self, trace: AgentTrace) -> None:
        validate(trace.model_dump(mode="json"), "trace.schema.json")
        await self._store.add(trace)
        query = str(trace.params.get("query", ""))
        await self._temporal_memory.add(
            TemporalRecord(
                record_id=trace.trace_id,
                tenant=trace.tenant,
                text=(
                    f"{trace.subject} 调用 {trace.tool} 查询 {query}；"
                    f"后续行为={trace.followup_behavior}；评价={trace.outcome_score}"
                ),
                entity_type="trace",
                entity_id=trace.trace_id,
                valid_from=trace.occurred_at,
                valid_to=trace.occurred_at + timedelta(days=30),
                recorded_at=trace.occurred_at,
                source_event_ids=trace.fact_ids,
            )
        )

    async def boosted_fact_ids(self, *, tenant: str, query: str) -> dict[str, float]:
        scores: dict[str, float] = {}
        for trace in await self._store.list(tenant=tenant, tool="search_context"):
            if trace.outcome_score is None or trace.outcome_score <= 0:
                continue
            trace_query = str(trace.params.get("query", ""))
            if query and trace_query and not (
                trace_query in query or query in trace_query
            ):
                continue
            for fact_id in trace.fact_ids:
                scores[fact_id] = max(scores.get(fact_id, 0.0), trace.outcome_score)
        return scores

    async def traces(self, *, tenant: str, tool: str | None = None) -> list[AgentTrace]:
        return await self._store.list(tenant=tenant, tool=tool)

"""§9.2 轨迹回流：记录 Agent 调用，写入 bi-temporal 记忆并影响后续召回。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Literal, Protocol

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


class PolicyDecision(BaseModel):
    kind: Literal["view", "row", "column", "asset", "injection"]
    decision: Literal["allow", "deny", "mask"]
    target: str
    reason: str = ""


class AgentTraceV2(BaseModel):
    trace_id: str = Field(default_factory=new_ulid, pattern=r"^[0-9A-HJKMNP-TV-Z]{26}$")
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    contract_version: Literal["v2"] = "v2"
    session_id: str = Field(min_length=1)
    span_id: str = Field(min_length=1)
    parent_span_id: str = ""
    step_index: int = Field(default=0, ge=0)
    subject: str = Field(min_length=1)
    tenant: str = Field(min_length=1)
    tool: str = Field(min_length=1)
    effective_scopes: list[str] = Field(default_factory=list)
    obo_subject: str = ""
    params: dict[str, Any] = Field(default_factory=dict)
    fact_ids: list[str] = Field(default_factory=list)
    asset_refs: list[str] = Field(default_factory=list)
    column_ids: list[str] = Field(default_factory=list)
    policy_decisions: list[PolicyDecision] = Field(default_factory=list)
    followup_behavior: str = ""
    outcome_score: float | None = Field(default=None, ge=0, le=1)
    injection_reasons: list[str] = Field(default_factory=list)
    plan: dict[str, Any] = Field(default_factory=dict)
    result: dict[str, Any] = Field(default_factory=dict)
    root_cause: str = ""


class TraceStore(Protocol):
    async def add(self, trace: AgentTrace) -> None: ...

    async def list(self, *, tenant: str, tool: str | None = None) -> list[AgentTrace]: ...


class TraceV2Store(Protocol):
    async def add_v2(self, trace: AgentTraceV2) -> None: ...

    async def list_v2(self, *, tenant: str, tool: str | None = None) -> list[AgentTraceV2]: ...


class InMemoryTraceStore:
    def __init__(self) -> None:
        self._traces: list[AgentTrace] = []
        self._traces_v2: list[AgentTraceV2] = []

    async def add(self, trace: AgentTrace) -> None:
        self._traces.append(trace)

    async def list(self, *, tenant: str, tool: str | None = None) -> list[AgentTrace]:
        return [
            trace
            for trace in self._traces
            if trace.tenant == tenant and (tool is None or trace.tool == tool)
        ]

    async def add_v2(self, trace: AgentTraceV2) -> None:
        self._traces_v2.append(trace)

    async def list_v2(self, *, tenant: str, tool: str | None = None) -> list[AgentTraceV2]:
        return [
            trace
            for trace in self._traces_v2
            if trace.tenant == tenant and (tool is None or trace.tool == tool)
        ]


class TraceFeedbackLoop:
    def __init__(
        self,
        store: TraceStore,
        temporal_memory: TemporalMemory,
        trace_v2_store: TraceV2Store | None = None,
    ) -> None:
        self._store = store
        self._temporal_memory = temporal_memory
        self._trace_v2_store: TraceV2Store = (
            trace_v2_store
            if trace_v2_store is not None
            else store if hasattr(store, "add_v2") else InMemoryTraceStore()
        )

    async def initialize(self) -> None:
        for store in dict.fromkeys([self._store, self._trace_v2_store]):
            initializer = getattr(store, "initialize", None)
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

    async def record_v2(self, trace: AgentTraceV2) -> None:
        validate(trace.model_dump(mode="json"), "agent_trace_v2.schema.json")
        await self._trace_v2_store.add_v2(trace)
        query = str(trace.params.get("query", ""))
        decisions = "; ".join(
            f"{item.kind}={item.decision}" for item in trace.policy_decisions
        )
        await self._temporal_memory.add(
            TemporalRecord(
                record_id=trace.trace_id,
                tenant=trace.tenant,
                text=(
                    f"v2 {trace.subject} 调用 {trace.tool} 查询 {query}；"
                    f"计划={trace.plan}；结果={trace.result}；根因={trace.root_cause}；"
                    f"列血缘={','.join(trace.column_ids)}；策略={decisions}；"
                    f"评价={trace.outcome_score}"
                ),
                entity_type="trace_v2",
                entity_id=trace.trace_id,
                valid_from=trace.occurred_at,
                valid_to=trace.occurred_at + timedelta(days=30),
                recorded_at=trace.occurred_at,
                source_event_ids=trace.fact_ids,
            )
        )

    async def traces_v2(
        self, *, tenant: str, tool: str | None = None
    ) -> list[AgentTraceV2]:
        return await self._trace_v2_store.list_v2(tenant=tenant, tool=tool)

    async def boosted_fact_ids(self, *, tenant: str, query: str) -> dict[str, float]:
        scores: dict[str, float] = {}
        traces = await self._store.list(tenant=tenant, tool="search_context")
        traces_v2 = await self._trace_v2_store.list_v2(
            tenant=tenant, tool="search_context"
        )
        for trace in [*traces, *traces_v2]:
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

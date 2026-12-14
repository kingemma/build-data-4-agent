"""M1 事实构建：由语义层生成带指标 URN、真实数值与字段血缘的 Fact。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable

from core.identity import Identity
from core.models import ContextPackage, Evidence, Fact, UnifiedEvent
from core.semantic_layer.models import FieldMapping
from core.semantic_layer.resolver import SemanticResolver


async def build_context_package(
    *,
    query_intent: str,
    as_of: datetime,
    events: list[UnifiedEvent],
    identity: Identity,
    token_budget: int,
    resolver: SemanticResolver,
    degraded_sources: list[str] | None = None,
    view_filter: Callable[[str], bool] | None = None,
    fact_filter: Callable[[str, list[FieldMapping]], bool] | None = None,
) -> ContextPackage:
    resolved = await resolver.resolve(events, query_intent, as_of)
    if view_filter is not None:
        resolved = [item for item in resolved if view_filter(item.metric.metric_urn)]
    if fact_filter is not None:
        resolved = [
            item for item in resolved
            if fact_filter(item.metric.metric_urn, item.mappings)
        ]
    facts: list[Fact] = []
    evidence: list[Evidence] = []
    token_used = 0
    for item in resolved:
        cost = len(item.fact.claim) + len(item.fact.fact_id)
        if token_used + cost > token_budget:
            break
        facts.append(item.fact)
        for event in item.events:
            evidence.append(
                Evidence(modality="record", ref=event.payload_ref, timestamp=event.event_time)
            )
        token_used += cost
    return ContextPackage(
        query_intent=query_intent,
        as_of=as_of,
        facts=facts,
        evidence=evidence,
        budget={"token_limit": token_budget, "token_used": token_used},
        acl={"tenant": identity.tenant, "scopes": sorted(identity.scopes)},
        degraded=bool(degraded_sources),
        degraded_sources=list(degraded_sources or []),
    )


def lineage_for(event: UnifiedEvent) -> dict[str, object]:
    return {
        "event_id": event.event_id,
        "source_id": event.source_id,
        "source_type": event.source_type.value,
        "event_time": event.event_time.isoformat(),
        "ingest_time": event.ingest_time.isoformat(),
        "entity_ref": event.entity_ref.model_dump(),
        "payload_ref": event.payload_ref,
        "payload_schema": event.payload_schema,
        "adapter": event.provenance.adapter,
        "connector_version": event.provenance.connector_version,
        "upstream_cursor": event.provenance.upstream_cursor,
    }


def current_time() -> datetime:
    return datetime.now(timezone.utc)

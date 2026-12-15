"""自然语言 → 指标 URN → 受控聚合 → 带字段血缘的 Fact。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from opentelemetry import trace

from core.infra.paths import default_data_dir
from core.models import Fact, UnifiedEvent, new_ulid
from core.semantic_layer.lineage_store import (
    ResolvedFactStore,
    deserialize_resolved,
    serialize_resolved,
)
from core.semantic_layer.models import FieldMapping, MetricDefinition
from core.semantic_layer.payload_store import PayloadStore
from core.semantic_layer.repository import SemanticRepository

VALIDITY_WINDOW = timedelta(days=1)


@dataclass(frozen=True)
class ResolvedFact:
    fact: Fact
    events: list[UnifiedEvent]
    mappings: list[FieldMapping]
    metric: MetricDefinition


class SemanticResolver:
    def __init__(
        self,
        repository: SemanticRepository,
        payload_store: PayloadStore,
        lineage_store: ResolvedFactStore | None = None,
    ) -> None:
        self._repository = repository
        self._payload_store = payload_store
        self._lineage = lineage_store or ResolvedFactStore(
            default_data_dir() / "resolver_lineage.db"
        )

    @property
    def repository(self) -> SemanticRepository:
        return self._repository

    @property
    def payload_store(self) -> PayloadStore:
        return self._payload_store

    def _remember(self, item: ResolvedFact) -> None:
        self._lineage.save(item.fact.fact_id, serialize_resolved(item))

    def get(self, fact_id: str) -> ResolvedFact | None:
        document = self._lineage.load_document(fact_id)
        if document is None:
            return None
        return deserialize_resolved(document)

    async def resolve(
        self, events: list[UnifiedEvent], query_intent: str, as_of: datetime
    ) -> list[ResolvedFact]:
        tracer = trace.get_tracer("domain-data-platform.semantic-layer")
        with tracer.start_as_current_span(
            "semantic.resolve",
            attributes={"semantic.query": query_intent, "semantic.event_count": len(events)},
        ) as span:
            metric = self._repository.resolve_metric(query_intent)
            span.set_attribute("semantic.metric", metric.metric_urn if metric else "system")
            if metric is None:
                return await self._resolve_system(events)
            return await self._resolve_metric(events, metric, as_of)

    async def _resolve_system(self, events: list[UnifiedEvent]) -> list[ResolvedFact]:
        metric = self._repository.system_metric
        resolved: list[ResolvedFact] = []
        for event in events:
            entity = self._repository.entity(event.entity_ref.type)
            fact = Fact(
                fact_id=f"fact-{event.event_id}",
                claim=metric.claim_template.format(
                    entity_name=entity.display_name,
                    entity_id=event.entity_ref.id,
                    period=event.event_time.strftime("%Y-%m-%d %H:%M"),
                ),
                value=1,
                metric_urn=metric.metric_urn,
                valid_from=event.event_time,
                valid_to=event.event_time + VALIDITY_WINDOW,
                provenance=[event.event_id],
                confidence=metric.confidence,
            )
            item = ResolvedFact(fact=fact, events=[event], mappings=[], metric=metric)
            self._remember(item)
            resolved.append(item)
        return resolved

    async def _resolve_metric(
        self, events: list[UnifiedEvent], metric: MetricDefinition, as_of: datetime
    ) -> list[ResolvedFact]:
        group = [
            event for event in events if event.entity_ref.type == metric.entity_type
        ]
        if not group:
            return []
        distinct_entities = {event.entity_ref.id for event in group}
        entity_id = (
            next(iter(distinct_entities)) if len(distinct_entities) == 1 else "全部"
        )

        payloads = [await self._payload_store.load(event.payload_ref) for event in group]
        mappings = self._repository.mappings_for(
            metric.metric_urn, group[0].payload_schema, as_of
        )
        if not mappings:
            return []
        value = self._aggregate(metric, payloads)
        entity = self._repository.entity(metric.entity_type)
        valid_from = min(event.event_time for event in group)
        valid_to = max(event.event_time for event in group) + VALIDITY_WINDOW
        fact = Fact(
            fact_id=f"fact-{new_ulid()}",
            claim=metric.claim_template.format(
                entity_name=entity.display_name,
                entity_id=entity_id,
                period=self._period(valid_from, valid_to - VALIDITY_WINDOW),
                display_name=metric.display_name,
                value=value,
                unit=metric.unit,
            ),
            value=value,
            metric_urn=metric.metric_urn,
            valid_from=valid_from,
            valid_to=valid_to,
            provenance=[event.event_id for event in group],
            confidence=min([metric.confidence, *[m.confidence for m in mappings]]),
        )
        item = ResolvedFact(fact=fact, events=group, mappings=mappings, metric=metric)
        self._remember(item)
        return [item]

    @staticmethod
    def _aggregate(metric: MetricDefinition, payloads: list[dict[str, Any]]) -> float:
        field = metric.field
        if metric.aggregation == "count":
            return float(sum(1 for payload in payloads if payload.get(field) is not None))
        if metric.aggregation == "sum":
            return float(sum(float(payload[field]) for payload in payloads if field in payload))
        present = [payload.get(field) for payload in payloads if field in payload]
        if not present:
            return 0.0
        return float(sum(1 for value in present if value) / len(present))

    @staticmethod
    def _period(start: datetime, end: datetime) -> str:
        left = start.astimezone(timezone.utc).strftime("%Y-%m-%d")
        right = end.astimezone(timezone.utc).strftime("%Y-%m-%d")
        return left if left == right else f"{left} ~ {right}"

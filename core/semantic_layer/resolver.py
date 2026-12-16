"""自然语言 → 确定性意图计划 → 受控聚合 → 带字段血缘的 Fact。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from opentelemetry import trace

from core.infra.paths import default_data_dir
from core.models import Fact, UnifiedEvent, new_ulid
from core.semantic_layer.compiler import (
    ControlledQueryExecutor,
    IntentPlan,
    SemanticCompiler,
)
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

    @property
    def compiler(self) -> SemanticCompiler:
        return SemanticCompiler(self._repository)

    @property
    def executor(self) -> ControlledQueryExecutor:
        return ControlledQueryExecutor(self._repository, self._payload_store)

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
            plan = self.compiler.compile_optional(query_intent, as_of=as_of)
            span.set_attribute(
                "semantic.metric", plan.metric_urn if plan else "system"
            )
            if plan is not None:
                span.set_attribute("semantic.plan_id", plan.plan_id)
                span.set_attribute(
                    "semantic.dimensions", ",".join(plan.dimensions)
                )
            if plan is None:
                return await self._resolve_system(events)
            return await self._resolve_plan(events, plan, as_of)

    async def _resolve_system(self, events: list[UnifiedEvent]) -> list[ResolvedFact]:
        metric = self._repository.system_metric
        resolved: list[ResolvedFact] = []
        for event in events:
            try:
                entity_name = self._repository.entity(event.entity_ref.type).display_name
            except KeyError:
                entity_name = event.entity_ref.type
            fact = Fact(
                fact_id=f"fact-{event.event_id}",
                claim=metric.claim_template.format(
                    entity_name=entity_name,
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

    async def _resolve_plan(
        self, events: list[UnifiedEvent], plan: IntentPlan, as_of: datetime
    ) -> list[ResolvedFact]:
        metric = self._repository.metric(plan.metric_urn)
        if metric is None:
            return []
        rows = await self.executor.execute(plan, events)
        if not rows:
            return []
        event_map = {event.event_id: event for event in events}
        entity = self._repository.entity(metric.entity_type)
        resolved: list[ResolvedFact] = []
        for row in rows:
            group_events = [event_map[event_id] for event_id in row["event_ids"]]
            if not group_events:
                continue
            mappings = self._repository.mappings_for(
                metric.metric_urn, group_events[0].payload_schema, as_of
            )
            if not mappings:
                mappings = self._repository.mappings_for_metric(metric.metric_urn, as_of)
            if not mappings:
                continue
            distinct_entities = {event.entity_ref.id for event in group_events}
            entity_id = (
                next(iter(distinct_entities)) if len(distinct_entities) == 1 else "全部"
            )
            value = float(row["value"])
            valid_from = min(event.event_time for event in group_events)
            valid_to = max(event.event_time for event in group_events) + VALIDITY_WINDOW
            claim = metric.claim_template.format(
                entity_name=entity.display_name,
                entity_id=entity_id,
                period=self._period(valid_from, valid_to - VALIDITY_WINDOW),
                display_name=metric.display_name,
                value=value,
                unit=metric.unit,
            )
            suffix = self._dimension_suffix(plan, row.get("group", {}))
            fact = Fact(
                fact_id=f"fact-{new_ulid()}",
                claim=claim + suffix,
                value=value,
                metric_urn=metric.metric_urn,
                valid_from=valid_from,
                valid_to=valid_to,
                provenance=[event.event_id for event in group_events],
                confidence=min([metric.confidence, *[m.confidence for m in mappings]]),
            )
            item = ResolvedFact(
                fact=fact, events=group_events, mappings=mappings, metric=metric
            )
            self._remember(item)
            resolved.append(item)
        return resolved

    def _dimension_suffix(self, plan: IntentPlan, group: dict[str, str]) -> str:
        if not plan.dimensions:
            return ""
        parts = []
        for name in plan.dimensions:
            dimension = self._repository.dimension(name)
            display = dimension.display_name if dimension else name
            parts.append(f"{display}={group.get(name, '')}")
        return "（" + "，".join(parts) + "）"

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

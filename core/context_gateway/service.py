"""Gateway 业务实现。所有工具：校验身份 → OTel span → 带 provenance 返回 → 审计。"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable

from opentelemetry.trace import Status, StatusCode
from pydantic import BaseModel

from core.adapter_sdk.base import SourceAdapter
from core.adapter_sdk.health import AdapterHealthRegistry
from core.adapter_sdk.resilience import (
    AuthRefreshRegistry,
    retry_with_backoff,
    traced_adapter_call,
)
from core.auth_context import resolve_auth_token
from core.compression.computer_use import TrajectoryCompressor
from core.compression.timeseries import Point, TimeseriesCompressor
from core.compression.video import VideoCompressor
from core.context_gateway.fact_builder import (
    build_context_package,
    current_time,
    lineage_for,
)
from core.context_gateway.permissions import PermissionGateway
from core.contract_validation import validate
from core.errors import (
    AdapterError,
    FatalAdapterError,
    FactNotFoundError,
    PlatformError,
)
from core.governance.audit import AuditTrail
from core.governance.evaluation_metrics import MetricsRegistry
from core.governance.injection_guard import InjectionGuard
from core.governance.trace_feedback import AgentTrace, TraceFeedbackLoop
from core.identity import Identity
from core.models import HealthStatus, SourceType, UnifiedEvent
from core.normalization.event_store import EventStore
from core.semantic_layer.resolver import SemanticResolver
from core.temporal_memory.protocol import TemporalMemory, TemporalRecord


class TimeWindow(BaseModel):
    start: datetime
    end: datetime


class GatewayService:
    def __init__(
        self,
        *,
        event_store: EventStore,
        permissions: PermissionGateway,
        audit: AuditTrail,
        semantic_resolver: SemanticResolver,
        temporal_memory: TemporalMemory,
        video_compressor: VideoCompressor,
        trajectory_compressor: TrajectoryCompressor,
        injection_guard: InjectionGuard,
        trace_feedback: TraceFeedbackLoop,
        metrics_registry: MetricsRegistry,
        health: AdapterHealthRegistry | None = None,
        auth_refresh: AuthRefreshRegistry | None = None,
    ) -> None:
        self._store = event_store
        self._permissions = permissions
        self._audit = audit
        self._resolver = semantic_resolver
        self._temporal_memory = temporal_memory
        self._video_compressor = video_compressor
        self._trajectory_compressor = trajectory_compressor
        self._injection_guard = injection_guard
        self._trace_feedback = trace_feedback
        self._metrics = metrics_registry
        self._health = health or AdapterHealthRegistry()
        self._auth_refresh = auth_refresh or AuthRefreshRegistry()

    async def initialize(self) -> None:
        await self._audit.initialize()
        await self._trace_feedback.initialize()

    async def ingest(self, adapter: SourceAdapter, cursor: str | None = None) -> int:
        source_id = getattr(adapter, "source_id", adapter.__class__.__name__)
        if adapter.health_check() == HealthStatus.DOWN:
            self._health.mark(source_id, HealthStatus.DOWN, "上游健康检查失败")
            raise FatalAdapterError("上游健康检查失败", source_id=source_id)

        async def collect() -> list[UnifiedEvent]:
            events: list[UnifiedEvent] = []
            async for event in adapter.fetch(cursor):
                events.append(event)
            return events

        try:
            with traced_adapter_call(source_id, "fetch"):
                events = await retry_with_backoff(
                    collect, refresh_auth=self._auth_refresh.refresh
                )
            for event in events:
                validate(event.model_dump(mode="json"), "unified_event.schema.json")
                await self._store.append(event)
                try:
                    payload = await self._resolver.payload_store.load(event.payload_ref)
                    text = json.dumps(payload, ensure_ascii=False)
                except KeyError:
                    text = event.payload_ref
                await self._temporal_memory.add(
                    TemporalRecord(
                        record_id=event.event_id,
                        tenant=event.acl.tenant,
                        text=text,
                        entity_type=event.entity_ref.type,
                        entity_id=event.entity_ref.id,
                        valid_from=event.event_time,
                        valid_to=event.event_time + timedelta(days=1),
                        recorded_at=event.ingest_time,
                        source_event_ids=[event.event_id],
                    )
                )
            self._health.mark(source_id, HealthStatus.OK)
            return len(events)
        except AdapterError as exc:
            self._health.mark(source_id, HealthStatus.DOWN, exc.message)
            raise

    async def probe_health(self, adapters: list[SourceAdapter]) -> dict[str, HealthStatus]:
        """按适配器健康检查更新注册表；异常或超时一律标记 DOWN。"""
        result: dict[str, HealthStatus] = {}
        for adapter in adapters:
            source_id = getattr(adapter, "source_id", adapter.__class__.__name__)
            try:
                status = adapter.health_check()
            except Exception:
                status = HealthStatus.DOWN
            result[source_id] = status
            if status == HealthStatus.OK:
                self._health.mark(source_id, HealthStatus.OK)
            else:
                self._health.mark(source_id, HealthStatus.DOWN, "健康探针未通过")
        return result

    async def ingest_all(
        self, adapters: list[SourceAdapter]
    ) -> tuple[int, list[BaseException]]:
        results = await asyncio.gather(
            *(self.ingest(adapter) for adapter in adapters),
            return_exceptions=True,
        )
        count = sum(result for result in results if isinstance(result, int))
        errors = [result for result in results if isinstance(result, BaseException)]
        return count, errors

    async def _visible_events(
        self, identity: Identity, query: str, as_of: datetime | None
    ) -> list[UnifiedEvent]:
        events = await self._store.search(
            tenant=identity.tenant, query=query, as_of=as_of, limit=1000
        )
        return [event for event in events if self._permissions.can_read_event(identity, event)]

    async def _event_by_fact_id(self, identity: Identity, fact_id: str) -> UnifiedEvent:
        event_id = fact_id.removeprefix("fact-")
        events = await self._store.get_by_ids(tenant=identity.tenant, event_ids=[event_id])
        if not events or not self._permissions.can_read_event(identity, events[0]):
            raise FactNotFoundError(fact_id)
        return events[0]

    async def _execute(
        self,
        tool_name: str,
        token: str | None,
        param_summary: dict[str, Any],
        operation: Callable[[Identity], Awaitable[tuple[Any, list[str]]]],
    ) -> Any:
        started = time.perf_counter()

        try:
            identity = self._permissions.resolve(resolve_auth_token(token))
        except PlatformError as exc:
            await self._write_audit(
                subject="anonymous", tenant="-", tool=tool_name,
                param_summary=param_summary, decision="deny", reason=exc.message,
                provenance_ids=[], duration_ms=self._elapsed_ms(started),
            )
            raise

        provenance_ids: list[str] = []
        decision = "deny"
        reason = ""
        with self._audit.start_span(
            tool_name, subject=identity.subject, tenant=identity.tenant,
            param_summary=param_summary,
        ) as span:
            try:
                self._permissions.authorize_identity(identity, tool_name)
                result, provenance_ids = await operation(identity)
                decision = "allow"
                span.set_attribute("mcp.provenance_count", len(provenance_ids))
                sanitized, injection_reasons = self._injection_guard.sanitize_json(result)
                if injection_reasons:
                    span.set_attribute("mcp.injection_detected", True)
                    span.set_attribute("mcp.injection_reasons", str(injection_reasons)[:512])
                await self._trace_feedback.record(
                    AgentTrace(
                        subject=identity.subject,
                        tenant=identity.tenant,
                        tool=tool_name,
                        params=param_summary,
                        fact_ids=self._extract_fact_ids(result),
                        injection_reasons=injection_reasons,
                    )
                )
                return sanitized
            except PlatformError as exc:
                reason = exc.message
                span.set_status(Status(StatusCode.ERROR, exc.code))
                span.set_attribute("mcp.denial_reason", exc.message)
                raise
            finally:
                await self._write_audit(
                    subject=identity.subject, tenant=identity.tenant, tool=tool_name,
                    param_summary=param_summary, decision=decision, reason=reason,
                    provenance_ids=provenance_ids, duration_ms=self._elapsed_ms(started),
                )

    @staticmethod
    def _elapsed_ms(started: float) -> int:
        return int((time.perf_counter() - started) * 1000)

    @staticmethod
    def _extract_fact_ids(payload: Any) -> list[str]:
        if not isinstance(payload, dict):
            return []
        facts = payload.get("facts")
        if isinstance(facts, list):
            return [
                fact["fact_id"] for fact in facts
                if isinstance(fact, dict) and "fact_id" in fact
            ]
        fact = payload.get("fact")
        if isinstance(fact, dict) and "fact_id" in fact:
            return [fact["fact_id"]]
        return []

    async def _write_audit(
        self, *, subject: str, tenant: str, tool: str, param_summary: dict[str, Any],
        decision: str, reason: str, provenance_ids: list[str], duration_ms: int,
    ) -> None:
        await self._audit.record(
            subject=subject, tenant=tenant, tool=tool, param_summary=param_summary,
            decision=decision, reason=reason, provenance_ids=provenance_ids,
            duration_ms=duration_ms,
        )

    async def list_capabilities(self, auth_token: str | None = None) -> dict[str, Any]:
        async def operation(identity: Identity) -> tuple[dict[str, Any], list[str]]:
            from core.errors import PermissionDeniedError

            allowed_tools = []
            for name in sorted(self._permissions.tool_names):
                try:
                    self._permissions.authorize_identity(identity, name)
                    allowed_tools.append(name)
                except PermissionDeniedError:
                    continue
            events = await self._visible_events(identity, "", None)
            sources = sorted({event.source_id for event in events})
            return {
                "tenant": identity.tenant,
                "tools": allowed_tools,
                "sources": sources,
                "metrics": [
                    metric.metric_urn for metric in self._resolver.repository.core_metrics
                ],
                "trust_boundary": "untrusted_external_data",
            }, []

        return await self._execute("list_capabilities", auth_token, {}, operation)

    async def search_context(
        self,
        query: str,
        auth_token: str | None = None,
        as_of: datetime | None = None,
        token_budget: int = 4000,
    ) -> dict[str, Any]:
        effective_as_of = as_of or current_time()

        async def operation(identity: Identity) -> tuple[dict[str, Any], list[str]]:
            if token_budget <= 0:
                raise PlatformError("token_budget 必须为正整数", code="INVALID_PARAMETER")
            events = await self._visible_events(identity, query, effective_as_of)
            hit_sources = {event.source_id for event in events}
            degraded = [
                source for source in self._health.degraded_sources()
                if source in hit_sources
            ]
            package = await build_context_package(
                query_intent=query, as_of=effective_as_of, events=events,
                identity=identity, token_budget=token_budget, resolver=self._resolver,
                degraded_sources=degraded,
            )
            scores = await self._trace_feedback.boosted_fact_ids(
                tenant=identity.tenant, query=query
            )
            if scores:
                package.facts.sort(
                    key=lambda fact: scores.get(fact.fact_id, 0.0), reverse=True
                )
            payload = package.model_dump(mode="json")
            validate(payload, "context_package.schema.json")
            return payload, [fact.provenance[0] for fact in package.facts]

        return await self._execute(
            "search_context", auth_token,
            {
                "query": query[:200],
                "as_of": effective_as_of.isoformat(),
                "token_budget": token_budget,
            },
            operation,
        )

    async def get_fact(self, fact_id: str, auth_token: str | None = None) -> dict[str, Any]:
        async def operation(identity: Identity) -> tuple[dict[str, Any], list[str]]:
            resolved = self._resolver.get(fact_id)
            if resolved is None:
                event = await self._event_by_fact_id(identity, fact_id)
                resolved = (await self._resolver.resolve([event], "", event.event_time))[0]
            payload = {
                "fact": resolved.fact.model_dump(mode="json"),
                "lineage": lineage_for(resolved.events[0]),
                "field_mappings": [
                    mapping.model_dump(mode="json") for mapping in resolved.mappings
                ],
                "trust_boundary": "untrusted_external_data",
            }
            return payload, resolved.fact.provenance

        return await self._execute("get_fact", auth_token, {"fact_id": fact_id}, operation)

    async def explain_provenance(self, fact_id: str, auth_token: str | None = None) -> dict[str, Any]:
        async def operation(identity: Identity) -> tuple[dict[str, Any], list[str]]:
            resolved = self._resolver.get(fact_id)
            if resolved is None:
                event = await self._event_by_fact_id(identity, fact_id)
                chain = [
                    {"node": "fact", "id": fact_id},
                    {"node": "unified_event", "id": event.event_id},
                    {"node": "source", "id": event.source_id, "adapter": event.provenance.adapter},
                    {"node": "raw_payload", "id": event.payload_ref},
                ]
                return {"fact_id": fact_id, "chain": chain}, [event.event_id]

            chain: list[dict[str, Any]] = [
                {"node": "fact", "id": fact_id, "metric_urn": resolved.metric.metric_urn},
                {"node": "metric_definition", "id": resolved.metric.metric_urn,
                 "display_name": resolved.metric.display_name},
            ]
            chain.extend(
                {
                    "node": "field_mapping",
                    "id": mapping.source_field,
                    "source_schema": mapping.source_schema,
                    "transform": mapping.transform,
                    "confidence": mapping.confidence,
                    "valid_from": mapping.valid_from.isoformat(),
                }
                for mapping in resolved.mappings
            )
            for event in resolved.events:
                chain.append({"node": "unified_event", "id": event.event_id})
            chain.append(
                {
                    "node": "source",
                    "id": resolved.events[0].source_id,
                    "adapter": resolved.events[0].provenance.adapter,
                }
            )
            chain.append({"node": "raw_payload", "id": resolved.events[0].payload_ref})
            return {"fact_id": fact_id, "chain": chain}, resolved.fact.provenance

        return await self._execute(
            "explain_provenance", auth_token, {"fact_id": fact_id}, operation
        )

    async def query_timeseries(
        self,
        entity_ref: dict[str, str],
        metric_urn: str,
        window: dict[str, str],
        granularity: str,
        auth_token: str | None = None,
    ) -> dict[str, Any]:
        time_window = TimeWindow.model_validate(window)
        if granularity not in {"hour", "day"}:
            raise PlatformError("granularity 仅支持 hour / day", code="INVALID_PARAMETER")

        async def operation(identity: Identity) -> tuple[dict[str, Any], list[str]]:
            query = entity_ref.get("id", "")
            events = await self._visible_events(identity, query, time_window.end)
            selected = [
                event for event in events
                if event.entity_ref.model_dump() == entity_ref
                and time_window.start <= event.event_time <= time_window.end
            ]
            points: list[Point] = []
            has_field_mapping = True
            for event in selected:
                mappings = self._resolver.repository.mappings_for(
                    metric_urn, event.payload_schema, time_window.end
                )
                if not mappings:
                    has_field_mapping = False
                    points.append(Point(event.event_time, 1.0))
                    continue
                payload = await self._resolver.payload_store.load(event.payload_ref)
                field = mappings[0].source_field
                if field not in payload:
                    raise PlatformError(
                        f"payload 缺少映射字段 {field}", code="FIELD_MAPPING_MISSING"
                    )
                points.append(Point(event.event_time, float(payload[field] or 0)))

            if not points:
                raise PlatformError("窗口内无可用数据点", code="EMPTY_WINDOW")
            segment = TimeseriesCompressor().compress(
                points, intent=metric_urn,
                source_event_ids=[event.event_id for event in selected],
            )
            segment.sampling_strategy.parameters["granularity"] = granularity
            if not has_field_mapping:
                segment.sampling_strategy.name = "m0_bucket_count"
            payload = segment.model_dump(mode="json")
            validate(payload, "compressed_segment.schema.json")
            return payload, segment.source_event_ids

        return await self._execute(
            "query_timeseries", auth_token,
            {"entity_ref": entity_ref, "metric_urn": metric_urn,
             "window": time_window.model_dump(mode="json"), "granularity": granularity},
            operation,
        )

    async def recall_as_known_at(
        self,
        query: str,
        moment: datetime,
        auth_token: str | None = None,
        valid_at: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """回答"我们当时知道什么"：按 recorded_at=ingest_time 过滤，非 MCP 工具。"""
        identity = self._permissions.authorize(
            resolve_auth_token(auth_token), "search_context"
        )
        records = await self._temporal_memory.recall(
            tenant=identity.tenant, query=query, valid_at=valid_at,
            recorded_at=moment, limit=10,
        )
        return [
            {
                "record_id": record.record_id,
                "text": record.text,
                "entity_type": record.entity_type,
                "entity_id": record.entity_id,
                "valid_from": record.valid_from.isoformat(),
                "recorded_at": record.recorded_at.isoformat(),
                "source_event_ids": record.source_event_ids,
            }
            for record in records
        ]

    async def describe_video(
        self,
        video_ref: str,
        auth_token: str | None = None,
        time_range: dict[str, str] | None = None,
        granularity: str | None = None,
    ) -> dict[str, Any]:
        async def operation(identity: Identity) -> tuple[dict[str, Any], list[str]]:
            candidates = await self._visible_events(identity, video_ref, None)
            selected: list[UnifiedEvent] = []
            for event in candidates:
                if event.source_type != SourceType.VIDEO:
                    continue
                if time_range:
                    window = TimeWindow.model_validate(time_range)
                    if not window.start <= event.event_time <= window.end:
                        continue
                payload = await self._resolver.payload_store.load(event.payload_ref)
                if payload.get("video_ref") == video_ref:
                    selected.append(event)
            if not selected:
                raise PlatformError("视频引用不存在或不可见", code="VIDEO_NOT_FOUND")
            segment = await self._video_compressor.compress(
                selected, intent=f"video:{video_ref}", token_budget=20000
            )
            payload = segment.model_dump(mode="json")
            validate(payload, "compressed_segment.schema.json")
            return payload, segment.source_event_ids

        return await self._execute(
            "describe_video", auth_token, {"video_ref": video_ref}, operation
        )

    async def replay_trajectory(
        self,
        trace_id: str,
        auth_token: str | None = None,
        step_range: dict[str, int] | None = None,
    ) -> dict[str, Any]:
        async def operation(identity: Identity) -> tuple[dict[str, Any], list[str]]:
            candidates = await self._visible_events(identity, trace_id, None)
            selected: list[UnifiedEvent] = []
            for event in candidates:
                if event.source_type != SourceType.COMPUTER_USE:
                    continue
                payload = await self._resolver.payload_store.load(event.payload_ref)
                if payload.get("trace_id") == trace_id:
                    selected.append(event)
            if not selected:
                raise PlatformError("轨迹不存在或不可见", code="TRACE_NOT_FOUND")
            segment = await self._trajectory_compressor.compress(
                selected, intent=trace_id, token_budget=4000
            )
            if step_range:
                start = step_range.get("start", 0)
                end = step_range.get("end")
                steps = [
                    step for step in segment.content["steps"]
                    if step["step_index"] >= start and (end is None or step["step_index"] <= end)
                ]
                segment.content["steps"] = steps
                segment.token_estimate = max(1, len(str(steps)) // 4)
            payload = segment.model_dump(mode="json")
            validate(payload, "compressed_segment.schema.json")
            return payload, segment.source_event_ids

        return await self._execute(
            "replay_trajectory", auth_token, {"trace_id": trace_id}, operation
        )

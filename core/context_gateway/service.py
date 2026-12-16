"""Gateway 业务实现。所有工具：校验身份 → OTel span → 带 provenance 返回 → 审计。"""

from __future__ import annotations

import asyncio
import json
import time
from contextvars import ContextVar
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable

from opentelemetry.trace import Status, StatusCode, get_current_span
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
    InjectionBlockedError,
    PermissionDeniedError,
    PlatformError,
    QualityBlockedError,
)
from core.governance.audit import AuditTrail
from core.governance.evaluation_metrics import MetricsRegistry
from core.governance.injection_guard import InjectionGuard
from core.governance.payload_mask import mask_scope, masked_columns
from core.governance.trace_feedback import (
    AgentTrace,
    AgentTraceV2,
    PolicyDecision,
    TraceFeedbackLoop,
)
from core.identity import Identity
from core.models import HealthStatus, SourceType, UnifiedEvent, new_ulid
from core.normalization.event_store import EventStore
from core.quality import QualityService
from core.retrieval.hybrid import HybridRetriever
from core.retrieval.models import RetrievalDocument, RetrievalHit
from core.retrieval.runtime import build_hybrid_retriever
from core.semantic_layer.compiler import IntentPlan, SemanticPlanStore
from core.semantic_layer.resolver import SemanticResolver
from core.security.config import SecuritySettings, SecurityStore
from core.security.dual_engine import DualEngineGuard
from core.temporal_memory.protocol import TemporalMemory, TemporalRecord


class TimeWindow(BaseModel):
    start: datetime
    end: datetime


_policy_decisions_var: ContextVar[list[PolicyDecision] | None] = ContextVar(
    "gateway_policy_decisions", default=None
)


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
        plan_store: SemanticPlanStore | None = None,
        retriever: HybridRetriever | None = None,
        quality: QualityService | None = None,
        security_settings: SecuritySettings | None = None,
        dual_engine_guard: DualEngineGuard | None = None,
    ) -> None:
        self._store = event_store
        self._permissions = permissions
        self._audit = audit
        self._resolver = semantic_resolver
        self._temporal_memory = temporal_memory
        self._video_compressor = video_compressor
        self._trajectory_compressor = trajectory_compressor
        self._injection_guard = injection_guard
        if security_settings is None:
            security_settings = SecurityStore().load_settings()
        self._dual_engine_guard = dual_engine_guard or DualEngineGuard(
            max_scan_chars=security_settings.dual_engine.max_scan_chars
        )
        self._dual_engine_block = security_settings.dual_engine.block_on_detection
        self._trace_feedback = trace_feedback
        self._metrics = metrics_registry
        self._health = health or AdapterHealthRegistry()
        self._auth_refresh = auth_refresh or AuthRefreshRegistry()
        self._plan_store = plan_store or SemanticPlanStore()
        self._retriever = retriever or build_hybrid_retriever()
        if quality is None:
            quality = QualityService(
                event_store=self._store,
                payload_store=self._resolver.payload_store,
                audit=self._audit,
                asset_catalog=getattr(self._permissions, "asset_catalog", None),
                data_policy_store=getattr(self._permissions, "data_policy_store", None),
            )
        self._quality = quality
        self._trace_steps: dict[str, int] = {}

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
            pending_documents: dict[str, list[RetrievalDocument]] = {}
            for event in events:
                validate(event.model_dump(mode="json"), "unified_event.schema.json")
                await self._store.append(event)
                try:
                    payload: dict[str, Any] | None = await self._resolver.payload_store.load(
                        event.payload_ref
                    )
                    text = json.dumps(payload, ensure_ascii=False)
                except KeyError:
                    payload = None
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
                pending_documents.setdefault(event.acl.tenant, []).append(
                    self._build_retrieval_document(event, payload)
                )
            for tenant, documents in pending_documents.items():
                await self._retriever.index_documents(tenant, documents)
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
        events, _ = await self._visible_events_with_blocks(identity, query, as_of)
        return events

    async def _visible_events_with_blocks(
        self, identity: Identity, query: str, as_of: datetime | None
    ) -> tuple[list[UnifiedEvent], list[Any]]:
        events = await self._store.search(
            tenant=identity.tenant, query=query, as_of=as_of, limit=1000
        )
        blocks = self._quality.active_blocks(identity.tenant)
        visible: list[UnifiedEvent] = []
        blocked_blocks: list[Any] = []
        for event in events:
            if not self._permissions.can_read_event(identity, event):
                self._record_policy_decision(
                    kind="row", decision="deny", target=event.event_id,
                    reason="事件 ACL 不可见",
                )
                continue
            try:
                payload = await self._resolver.payload_store.load(event.payload_ref)
            except KeyError:
                payload = None
            if not self._permissions.can_read_payload(identity, payload):
                self._record_policy_decision(
                    kind="row", decision="deny", target=event.payload_schema,
                    reason="行策略不可见",
                )
                continue
            block = self._quality.matching_block(identity.tenant, event, blocks)
            if block is not None:
                blocked_blocks.append(block)
                self._record_policy_decision(
                    kind="row", decision="deny", target=event.event_id,
                    reason=f"质量规则阻断: {block.rule_id or '-'}",
                )
                continue
            visible.append(event)
        return visible, blocked_blocks

    @staticmethod
    def _raise_quality_blocked(blocks: list[Any], context: str) -> None:
        rule_ids = sorted({block.rule_id for block in blocks if block.rule_id})
        raise QualityBlockedError(
            f"{context}被质量规则阻断: {', '.join(rule_ids) or '未知规则'}",
            rule_ids=rule_ids,
        )

    def _ensure_events_not_blocked(
        self, identity: Identity, events: list[UnifiedEvent]
    ) -> None:
        if not events:
            return
        blocks = self._quality.active_blocks(identity.tenant)
        matched: list[Any] = []
        for event in events:
            block = self._quality.matching_block(identity.tenant, event, blocks)
            if block is not None:
                matched.append(block)
                self._record_policy_decision(
                    kind="row", decision="deny", target=event.event_id,
                    reason=f"质量规则阻断: {block.rule_id or '-'}",
                )
        if matched:
            self._raise_quality_blocked(matched, "fact ")

    @staticmethod
    def _quality_fact_chain(record: Any) -> list[dict[str, Any]]:
        fact = record.fact
        chain: list[dict[str, Any]] = [
            {"node": "fact", "id": fact.fact_id, "metric_urn": fact.metric_urn},
            {"node": "quality_rule", "id": record.rule_id or "unknown"},
            {"node": "quality_run", "id": record.run_id or "unknown"},
        ]
        if record.target.asset_ref:
            chain.append({"node": "asset", "id": record.target.asset_ref})
        if record.target.source_id:
            chain.append({"node": "source", "id": record.target.source_id})
        chain.append(
            {
                "node": "target",
                "id": record.target.label,
                "entity_type": record.target.entity_type,
            }
        )
        return chain

    def _quality_fact_payload(self, record: Any) -> dict[str, Any]:
        fact = record.fact
        return {
            "fact": fact.model_dump(mode="json"),
            "lineage": {
                "fact_id": fact.fact_id,
                "chain": self._quality_fact_chain(record),
            },
            "field_mappings": [],
            "quality": {
                "rule_id": record.rule_id,
                "run_id": record.run_id,
                "status": record.status,
                "target": record.target.model_dump(mode="json"),
                "metrics": record.metrics,
            },
            "trust_boundary": "untrusted_external_data",
        }

    # ---- 阶段 3：混合检索（tenant + ACL 前置过滤，后再关键词/向量/重排融合） ----

    @staticmethod
    def _retrieval_text(event: UnifiedEvent, payload: dict[str, Any] | None) -> str:
        payload_text = (
            json.dumps(payload, ensure_ascii=False, sort_keys=True)
            if payload is not None
            else event.payload_ref
        )
        parts = [
            event.source_id,
            event.entity_ref.type,
            event.entity_ref.id,
            " ".join(event.semantic_tags),
            payload_text,
        ]
        return " ".join(part for part in parts if part)

    def _build_retrieval_document(
        self, event: UnifiedEvent, payload: dict[str, Any] | None
    ) -> RetrievalDocument:
        return RetrievalDocument(
            doc_id=event.event_id,
            tenant=event.acl.tenant,
            scopes=list(event.acl.scopes),
            text=self._retrieval_text(event, payload),
            source_id=event.source_id,
            source_type=event.source_type.value,
            entity_type=event.entity_ref.type,
            entity_id=event.entity_ref.id,
            semantic_tags=list(event.semantic_tags),
            event_time=event.event_time,
            payload_ref=event.payload_ref,
            payload_schema=event.payload_schema,
        )

    async def _retrieve_visible_events(
        self, identity: Identity, query: str, as_of: datetime | None,
        *, limit: int | None = None,
    ) -> tuple[list[UnifiedEvent], list[RetrievalHit], dict[str, int]]:
        """先在租户内做事件 ACL + 行策略前置过滤，再对可见文档做混合检索与重排。"""
        from opentelemetry import trace

        from core.retrieval.providers import lexical_similarity

        tracer = trace.get_tracer("domain-data-platform.storage")
        with tracer.start_as_current_span(
            "storage.event_store.search",
            attributes={"storage.tenant": identity.tenant, "storage.query": query[:100]},
        ):
            candidates = await self._store.search(
                tenant=identity.tenant, query="", as_of=as_of, limit=10000
            )
        visible_entries: list[tuple[UnifiedEvent, dict[str, Any] | None]] = []
        denied_scope = 0
        denied_row = 0
        blocked_matches: list[Any] = []
        blocks = self._quality.active_blocks(identity.tenant)
        lowered_query = query.strip()
        for event in candidates:
            if not self._permissions.can_read_event(identity, event):
                denied_scope += 1
                if lowered_query and lexical_similarity(
                    lowered_query, self._retrieval_text(event, None)
                ) > 0:
                    self._record_policy_decision(
                        kind="row", decision="deny", target=event.event_id,
                        reason="事件 ACL 不可见",
                    )
                continue
            try:
                payload = await self._resolver.payload_store.load(event.payload_ref)
            except KeyError:
                payload = None
            if not self._permissions.can_read_payload(identity, payload):
                denied_row += 1
                if lowered_query and lexical_similarity(
                    lowered_query, self._retrieval_text(event, payload)
                ) > 0:
                    self._record_policy_decision(
                        kind="row", decision="deny", target=event.payload_schema,
                        reason="行策略不可见",
                    )
                continue
            block = self._quality.matching_block(identity.tenant, event, blocks)
            if block is not None:
                if not lowered_query or lexical_similarity(
                    lowered_query, self._retrieval_text(event, payload)
                ) > 0:
                    blocked_matches.append(block)
                    self._record_policy_decision(
                        kind="row", decision="deny", target=event.event_id,
                        reason=f"质量规则阻断: {block.rule_id or '-'}",
                    )
                continue
            visible_entries.append((event, payload))
        documents = [
            self._build_retrieval_document(event, payload)
            for event, payload in visible_entries
        ]
        hits = await self._retriever.rank_documents(
            query,
            documents,
            tenant=identity.tenant,
            allowed_scopes=set(identity.scopes),
            as_of=as_of,
            limit=limit,
        )
        event_map = {event.event_id: event for event, _ in visible_entries}
        selected_events: list[UnifiedEvent] = []
        selected_hits: list[RetrievalHit] = []
        for hit in hits:
            event = event_map.get(hit.doc_id)
            if event is None:
                continue
            selected_events.append(event)
            selected_hits.append(hit)
        if not selected_events and blocked_matches:
            self._raise_quality_blocked(blocked_matches, f"查询「{query}」")
        counts = {
            "visible_candidates": len(visible_entries),
            "hits": len(selected_hits),
            "denied_scope": denied_scope,
            "denied_row": denied_row,
            "blocked_quality": len(blocked_matches),
        }
        return selected_events, selected_hits, counts

    async def _event_by_fact_id(self, identity: Identity, fact_id: str) -> UnifiedEvent:
        event_id = fact_id.removeprefix("fact-")
        events = await self._store.get_by_ids(tenant=identity.tenant, event_ids=[event_id])
        if not events or not self._permissions.can_read_event(identity, events[0]):
            raise FactNotFoundError(fact_id)
        block = self._quality.matching_block(identity.tenant, events[0])
        if block is not None:
            self._record_policy_decision(
                kind="row", decision="deny", target=events[0].event_id,
                reason=f"质量规则阻断: {block.rule_id or '-'}",
            )
            self._raise_quality_blocked([block], f"fact {fact_id} ")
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
        result: Any = None
        injection_reasons: list[str] = []
        policy_decisions: list[PolicyDecision] = []
        context_token = _policy_decisions_var.set(policy_decisions)
        try:
            with self._audit.start_span(
                tool_name, subject=identity.subject, tenant=identity.tenant,
                param_summary=param_summary,
            ) as span:
                try:
                    self._permissions.authorize_identity(identity, tool_name)
                    param_scan = self._dual_engine_guard.scan(param_summary)
                    if param_scan.flagged:
                        span.set_attribute("mcp.injection_detected", True)
                        span.set_attribute(
                            "mcp.injection_reasons", str(param_scan.reasons)[:512]
                        )
                        policy_decisions.append(
                            PolicyDecision(
                                kind="injection", decision="deny", target="params",
                                reason=";".join(param_scan.reasons),
                            )
                        )
                        if self._dual_engine_block:
                            raise InjectionBlockedError(
                                "双引擎注入检测命中（参数），已阻断: "
                                + ", ".join(param_scan.reasons),
                                reasons=param_scan.reasons,
                            )
                        injection_reasons = list(param_scan.reasons)
                    with mask_scope(identity):
                        result, provenance_ids = await operation(identity)
                        masked = masked_columns()
                    for column in dict.fromkeys(masked):
                        policy_decisions.append(
                            PolicyDecision(
                                kind="column", decision="mask", target=column,
                                reason="列脱敏",
                            )
                        )
                    sanitized, result_injection = self._injection_guard.sanitize_json(result)
                    injection_reasons = sorted(
                        set(injection_reasons) | set(result_injection)
                    )
                    result_scan = self._dual_engine_guard.scan(result)
                    if result_scan.flagged:
                        injection_reasons = sorted(
                            set(injection_reasons) | set(result_scan.reasons)
                        )
                        if self._dual_engine_block:
                            span.set_attribute("mcp.injection_detected", True)
                            span.set_attribute(
                                "mcp.injection_reasons", str(injection_reasons)[:512]
                            )
                            policy_decisions.append(
                                PolicyDecision(
                                    kind="injection", decision="deny", target="result",
                                    reason=";".join(injection_reasons),
                                )
                            )
                            raise InjectionBlockedError(
                                "双引擎注入检测命中（返回），已阻断: "
                                + ", ".join(injection_reasons),
                                reasons=injection_reasons,
                            )
                    if injection_reasons:
                        span.set_attribute("mcp.injection_detected", True)
                        span.set_attribute("mcp.injection_reasons", str(injection_reasons)[:512])
                        policy_decisions.append(
                            PolicyDecision(
                                kind="injection", decision="mask", target="result",
                                reason=";".join(injection_reasons),
                            )
                        )
                    decision = "allow"
                    span.set_attribute("mcp.provenance_count", len(provenance_ids))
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
                    span.set_attribute("policy.decisions", str([item.model_dump() for item in policy_decisions])[:512])
                    raise
                finally:
                    await self._write_audit(
                        subject=identity.subject, tenant=identity.tenant, tool=tool_name,
                        param_summary=param_summary, decision=decision, reason=reason,
                        provenance_ids=provenance_ids, duration_ms=self._elapsed_ms(started),
                    )
                    await self._record_agent_trace_v2(
                        identity=identity,
                        tool=tool_name,
                        params=param_summary,
                        result=result,
                        decision=decision,
                        reason=reason,
                        injection_reasons=injection_reasons,
                        policy_decisions=policy_decisions,
                    )
        finally:
            _policy_decisions_var.reset(context_token)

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

    @staticmethod
    def _record_policy_decision(
        *, kind: str, decision: str, target: str, reason: str = ""
    ) -> None:
        decisions = _policy_decisions_var.get()
        if decisions is None:
            return
        decisions.append(
            PolicyDecision(kind=kind, decision=decision, target=target, reason=reason)
        )

    async def _extract_lineage_refs(
        self, payload: Any, fact_ids: list[str]
    ) -> tuple[list[str], list[str]]:
        assets: set[str] = set()
        columns: set[str] = set()
        if isinstance(payload, dict):
            for node in payload.get("chain", []) or []:
                if not isinstance(node, dict):
                    continue
                if node.get("node") == "asset" and node.get("id"):
                    assets.add(str(node["id"]))
                if node.get("node") == "column" and node.get("id"):
                    columns.add(str(node["id"]))
            for mapping in payload.get("field_mappings", []) or []:
                if not isinstance(mapping, dict) or not mapping.get("asset_ref"):
                    continue
                asset_ref = str(mapping["asset_ref"])
                assets.add(asset_ref)
                columns.add(f"{asset_ref}.{mapping.get('source_field')}")
        for fact_id in fact_ids:
            resolved = self._resolver.get(fact_id)
            if resolved is None:
                continue
            for mapping in resolved.mappings:
                if not mapping.asset_ref:
                    continue
                assets.add(mapping.asset_ref)
                columns.add(f"{mapping.asset_ref}.{mapping.source_field}")
        return sorted(assets), sorted(columns)

    async def _record_agent_trace_v2(
        self,
        *,
        identity: Identity,
        tool: str,
        params: dict[str, Any],
        result: Any,
        decision: str,
        reason: str,
        injection_reasons: list[str],
        policy_decisions: list[PolicyDecision],
    ) -> None:
        current = get_current_span()
        span_context = current.get_span_context()
        if span_context.is_valid:
            session_id = format(span_context.trace_id, "032x")
            span_id = format(span_context.span_id, "016x")
        else:
            session_id = new_ulid()
            span_id = "0" * 16
        parent = getattr(current, "parent", None)
        parent_context = (
            parent.get_span_context() if hasattr(parent, "get_span_context") else None
        )
        parent_span_id = (
            format(parent_context.span_id, "016x")
            if parent_context is not None and parent_context.is_valid
            else ""
        )
        step_index = self._trace_steps.get(session_id, 0)
        self._trace_steps[session_id] = step_index + 1
        fact_ids = self._extract_fact_ids(result)
        asset_refs, column_ids = await self._extract_lineage_refs(result, fact_ids)
        if decision == "deny" and not any(
            item.decision == "deny" for item in policy_decisions
        ):
            policy_decisions.append(
                PolicyDecision(kind="view", decision="deny", target=tool, reason=reason)
            )
        result_summary: dict[str, Any] = {
            "status": "ok" if decision == "allow" else "denied",
            "fact_count": len(fact_ids),
            "asset_count": len(asset_refs),
            "column_count": len(column_ids),
            "injection_detected": bool(injection_reasons),
        }
        if isinstance(result, dict):
            for key in ("token_estimate", "total_steps", "step_count"):
                if key in result:
                    result_summary[key] = result[key]
        if decision != "allow":
            denied_reasons = [
                item.reason for item in policy_decisions
                if item.decision == "deny" and item.reason
            ]
            root_cause = reason or (denied_reasons[0] if denied_reasons else "denied")
        elif injection_reasons:
            root_cause = ";".join(injection_reasons)
        else:
            root_cause = ""
        intent = (
            params.get("query")
            or params.get("fact_id")
            or params.get("video_ref")
            or params.get("trace_id")
            or tool
        )
        trace = AgentTraceV2(
            session_id=session_id,
            span_id=span_id,
            parent_span_id=parent_span_id,
            step_index=step_index,
            subject=identity.subject,
            tenant=identity.tenant,
            tool=tool,
            effective_scopes=sorted(identity.scopes),
            obo_subject=identity.on_behalf_of.subject if identity.on_behalf_of else "",
            params=params,
            fact_ids=fact_ids,
            asset_refs=asset_refs,
            column_ids=column_ids,
            policy_decisions=list(policy_decisions),
            injection_reasons=list(injection_reasons),
            plan={"intent": str(intent), "tool": tool, "params": params},
            result=result_summary,
            root_cause=root_cause,
        )
        try:
            await self._trace_feedback.record_v2(trace)
        except Exception as exc:
            current.set_attribute("trace.v2_error", str(exc)[:256])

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
            repository = self._resolver.repository
            return {
                "tenant": identity.tenant,
                "tools": allowed_tools,
                "sources": sources,
                "metrics": [
                    metric.metric_urn for metric in repository.core_metrics
                ],
                "views": [
                    view.view_urn
                    for view in repository.views
                    if not view.scopes or set(view.scopes) & set(identity.scopes)
                ],
                "dimensions": [dimension.name for dimension in repository.dimensions],
                "ontology_version": repository.ontology.version,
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
            events, _, _ = await self._retrieve_visible_events(
                identity, query, effective_as_of
            )
            hit_sources = {event.source_id for event in events}
            degraded = [
                source for source in self._health.degraded_sources()
                if source in hit_sources
            ]
            filtered_urns: list[str] = []
            column_denied_urns: list[str] = []
            asset_denied_urns: list[str] = []

            def view_filter(metric_urn: str) -> bool:
                allowed = self._permissions.can_read_view(identity, metric_urn)
                if not allowed:
                    filtered_urns.append(metric_urn)
                    self._record_policy_decision(
                        kind="view", decision="deny", target=metric_urn,
                        reason="视图不可见",
                    )
                return allowed

            def fact_filter(metric_urn: str, mappings: list[Any]) -> bool:
                for mapping in mappings:
                    asset_ref = getattr(mapping, "asset_ref", None)
                    if self._permissions.can_read_asset(identity, asset_ref):
                        continue
                    asset_denied_urns.append(metric_urn)
                    self._record_policy_decision(
                        kind="asset", decision="deny", target=asset_ref or metric_urn,
                        reason="资产目录不可见",
                    )
                    return False
                allowed = self._permissions.can_read_mappings(identity, mappings)
                if not allowed:
                    column_denied_urns.append(metric_urn)
                    self._record_policy_decision(
                        kind="column", decision="deny", target=metric_urn,
                        reason="列策略不可见",
                    )
                return allowed

            package = await build_context_package(
                query_intent=query, as_of=effective_as_of, events=events,
                identity=identity, token_budget=token_budget, resolver=self._resolver,
                degraded_sources=degraded, view_filter=view_filter,
                fact_filter=fact_filter,
            )
            for metric_urn in dict.fromkeys(filtered_urns):
                await self._write_audit(
                    subject=identity.subject, tenant=identity.tenant,
                    tool="search_context",
                    param_summary={"query": query[:200], "metric_urn": metric_urn},
                    decision="deny", reason=f"视图不可见: {metric_urn}",
                    provenance_ids=[], duration_ms=0,
                )
            for metric_urn in dict.fromkeys(asset_denied_urns):
                await self._write_audit(
                    subject=identity.subject, tenant=identity.tenant,
                    tool="search_context",
                    param_summary={"query": query[:200], "metric_urn": metric_urn},
                    decision="deny", reason="资产目录不可见",
                    provenance_ids=[], duration_ms=0,
                )
            for metric_urn in dict.fromkeys(column_denied_urns):
                await self._write_audit(
                    subject=identity.subject, tenant=identity.tenant,
                    tool="search_context",
                    param_summary={"query": query[:200], "metric_urn": metric_urn},
                    decision="deny", reason=f"列策略不可见: {metric_urn}",
                    provenance_ids=[], duration_ms=0,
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
            if fact_id.startswith("qfact-"):
                record = self._quality.get_quality_fact(identity.tenant, fact_id)
                return self._quality_fact_payload(record), list(record.fact.provenance)
            resolved = self._resolver.get(fact_id)
            if resolved is None:
                event = await self._event_by_fact_id(identity, fact_id)
                resolved = (await self._resolver.resolve([event], "", event.event_time))[0]
            self._ensure_events_not_blocked(identity, resolved.events)
            if not self._permissions.can_read_mappings(identity, resolved.mappings):
                raise PermissionDeniedError(f"列策略不可见: {fact_id}")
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
            if fact_id.startswith("qfact-"):
                record = self._quality.get_quality_fact(identity.tenant, fact_id)
                return {
                    "fact_id": fact_id,
                    "chain": self._quality_fact_chain(record),
                    "quality": {
                        "rule_id": record.rule_id,
                        "run_id": record.run_id,
                        "status": record.status,
                        "metrics": record.metrics,
                    },
                    "valid_from": record.fact.valid_from.isoformat(),
                    "valid_to": record.fact.valid_to.isoformat(),
                }, list(record.fact.provenance)
            resolved = self._resolver.get(fact_id)
            if resolved is not None and not self._permissions.can_read_mappings(
                identity, resolved.mappings
            ):
                raise PermissionDeniedError(f"列策略不可见: {fact_id}")
            if resolved is None:
                event = await self._event_by_fact_id(identity, fact_id)
                chain = [
                    {"node": "fact", "id": fact_id},
                    {"node": "unified_event", "id": event.event_id},
                    {"node": "source", "id": event.source_id, "adapter": event.provenance.adapter},
                    {"node": "raw_payload", "id": event.payload_ref},
                ]
                return {"fact_id": fact_id, "chain": chain}, [event.event_id]

            self._ensure_events_not_blocked(identity, resolved.events)
            chain: list[dict[str, Any]] = [
                {"node": "fact", "id": fact_id, "metric_urn": resolved.metric.metric_urn},
                {"node": "metric_definition", "id": resolved.metric.metric_urn,
                 "display_name": resolved.metric.display_name},
            ]
            for mapping in resolved.mappings:
                chain.append(
                    {
                        "node": "field_mapping",
                        "id": mapping.source_field,
                        "source_schema": mapping.source_schema,
                        "asset_ref": mapping.asset_ref,
                        "transform": mapping.transform,
                        "confidence": mapping.confidence,
                        "valid_from": mapping.valid_from.isoformat(),
                    }
                )
                if mapping.asset_ref:
                    chain.append({"node": "asset", "id": mapping.asset_ref})
                    chain.append(
                        {
                            "node": "column",
                            "id": f"{mapping.asset_ref}.{mapping.source_field}",
                            "asset_ref": mapping.asset_ref,
                            "column": mapping.source_field,
                        }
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
        metric = self._resolver.repository.metric(metric_urn)
        if metric is None:
            raise PlatformError(f"未知指标: {metric_urn}", code="UNKNOWN_METRIC")
        if entity_ref.get("type") != metric.entity_type:
            raise PlatformError(
                "metric_urn 与 entity_ref 实体类型不一致",
                code="METRIC_ENTITY_MISMATCH",
            )

        async def operation(identity: Identity) -> tuple[dict[str, Any], list[str]]:
            query = entity_ref.get("id", "")
            events, blocked = await self._visible_events_with_blocks(
                identity, query, time_window.end
            )
            if not events and blocked:
                self._raise_quality_blocked(blocked, "时间序列查询")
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
                if not self._permissions.can_read_mappings(identity, mappings):
                    raise PermissionDeniedError(f"列策略不可见: {metric_urn}")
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
                "text": self._masked_recall_text(identity, record.text),
                "entity_type": record.entity_type,
                "entity_id": record.entity_id,
                "valid_from": record.valid_from.isoformat(),
                "recorded_at": record.recorded_at.isoformat(),
                "source_event_ids": record.source_event_ids,
            }
            for record in records
        ]

    def _masked_recall_text(self, identity: Identity, text: str) -> str:
        """bi-temporal 记忆中的原始 payload 文本召回前同样应用列 mask。"""
        try:
            payload = json.loads(text)
        except (TypeError, ValueError):
            return text
        if not isinstance(payload, dict):
            return text
        masked = self._permissions.mask_for_identity(identity, payload)
        return json.dumps(masked, ensure_ascii=False) if masked != payload else text

    async def describe_video(
        self,
        video_ref: str,
        auth_token: str | None = None,
        time_range: dict[str, str] | None = None,
        granularity: str | None = None,
    ) -> dict[str, Any]:
        async def operation(identity: Identity) -> tuple[dict[str, Any], list[str]]:
            candidates, blocked = await self._visible_events_with_blocks(
                identity, video_ref, None
            )
            if not candidates and blocked:
                self._raise_quality_blocked(blocked, "视频查询")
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
            candidates, blocked = await self._visible_events_with_blocks(
                identity, trace_id, None
            )
            if not candidates and blocked:
                self._raise_quality_blocked(blocked, "轨迹查询")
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

    # ---- 阶段 3：混合检索诊断 / 重索引（Admin 内部能力，不新增 MCP 工具） ----

    async def retrieval_status(self, auth_token: str | None = None) -> dict[str, Any]:
        identity = self._permissions.resolve(resolve_auth_token(auth_token))
        events = await self._store.search(
            tenant=identity.tenant, query="", as_of=None, limit=10000
        )
        return {
            "tenant": identity.tenant,
            "event_count": len(events),
            **self._retriever.status(tenant=identity.tenant),
            "permission_prefilter": (
                "tenant+scopes+as_of+row_policy before scoring/rerank"
            ),
        }

    async def retrieval_search(
        self,
        query: str,
        auth_token: str | None = None,
        *,
        as_of: datetime | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        identity = self._permissions.resolve(resolve_auth_token(auth_token))
        try:
            if "admin:read" not in identity.scopes:
                self._permissions.authorize_identity(identity, "search_context")
            if not query.strip():
                raise PlatformError("query 不能为空", code="INVALID_PARAMETER")
            if limit is not None and (limit <= 0 or limit > 200):
                raise PlatformError(
                    "limit 必须在 1..200", code="INVALID_PARAMETER"
                )
            _events, hits, counts = await self._retrieve_visible_events(
                identity, query, as_of, limit=limit
            )
        except PlatformError as exc:
            await self._write_audit(
                subject=identity.subject, tenant=identity.tenant,
                tool="retrieval_search", param_summary={"query": query[:200]},
                decision="deny", reason=exc.message, provenance_ids=[],
                duration_ms=self._elapsed_ms(started),
            )
            raise
        await self._write_audit(
            subject=identity.subject, tenant=identity.tenant,
            tool="retrieval_search",
            param_summary={
                "query": query[:200],
                "as_of": as_of.isoformat() if as_of else None,
                "limit": limit,
            },
            decision="allow", reason="",
            provenance_ids=[hit.doc_id for hit in hits],
            duration_ms=self._elapsed_ms(started),
        )
        return {
            "query": query,
            "as_of": as_of.isoformat() if as_of else None,
            "tenant": identity.tenant,
            "retrieval": self._retriever.describe(),
            "hits": [hit.model_dump(mode="json") for hit in hits],
            "counts": counts,
            "trust_boundary": "untrusted_external_data",
        }

    async def retrieval_reindex(self, auth_token: str | None = None) -> dict[str, Any]:
        started = time.perf_counter()
        identity = self._permissions.resolve(resolve_auth_token(auth_token))
        try:
            if "admin:write" not in identity.scopes:
                raise PermissionDeniedError("重索引需要 admin:write scope")
            events = await self._store.search(
                tenant=identity.tenant, query="", as_of=None, limit=10000
            )
            documents: list[RetrievalDocument] = []
            for event in events:
                try:
                    payload: dict[str, Any] | None = (
                        await self._resolver.payload_store.load(event.payload_ref)
                    )
                except KeyError:
                    payload = None
                documents.append(self._build_retrieval_document(event, payload))
            self._retriever.index.clear(identity.tenant)
            await self._retriever.index_documents(identity.tenant, documents)
        except PlatformError as exc:
            await self._write_audit(
                subject=identity.subject, tenant=identity.tenant,
                tool="retrieval_reindex", param_summary={},
                decision="deny", reason=exc.message, provenance_ids=[],
                duration_ms=self._elapsed_ms(started),
            )
            raise
        await self._write_audit(
            subject=identity.subject, tenant=identity.tenant,
            tool="retrieval_reindex", param_summary={"documents": len(documents)},
            decision="allow", reason="",
            provenance_ids=[document.doc_id for document in documents],
            duration_ms=self._elapsed_ms(started),
        )
        return {
            "tenant": identity.tenant,
            "indexed": len(documents),
            "index": self._retriever.index.stats(tenant=identity.tenant),
            "retrieval": self._retriever.describe(),
        }

    # ---- 阶段 2：确定性语义编译 / 受控执行 / 计划回放（Admin 内部能力，不新增 MCP 工具） ----

    def _semantic_dimension_documents(self, plan: IntentPlan) -> list[dict[str, Any]]:
        return [
            dimension.model_dump(mode="json")
            for dimension in self._resolver.repository.dimensions
            if dimension.name in plan.dimensions
        ]

    def _semantic_views(self, plan: IntentPlan) -> list[dict[str, Any]]:
        wanted = set(plan.views)
        return [
            view.model_dump(mode="json")
            for view in self._resolver.repository.views
            if view.view_urn in wanted
        ]

    async def compile_semantic_query(
        self,
        query: str,
        auth_token: str | None = None,
        *,
        as_of: datetime | None = None,
        dimensions: list[str] | None = None,
        filters: list[Any] | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        identity = self._permissions.resolve(resolve_auth_token(auth_token))
        try:
            plan = self._resolver.compiler.compile(
                query,
                as_of=as_of,
                scopes=set(identity.scopes),
                dimensions=dimensions,
                filters=filters,
                limit=limit,
            )
        except PlatformError as exc:
            await self._write_audit(
                subject=identity.subject, tenant=identity.tenant,
                tool="semantic_compile", param_summary={"query": query[:200]},
                decision="deny", reason=exc.message, provenance_ids=[],
                duration_ms=self._elapsed_ms(started),
            )
            raise
        self._plan_store.save(plan, tenant=identity.tenant, subject=identity.subject)
        await self._write_audit(
            subject=identity.subject, tenant=identity.tenant,
            tool="semantic_compile", param_summary={"query": query[:200]},
            decision="allow", reason="", provenance_ids=[],
            duration_ms=self._elapsed_ms(started),
        )
        return {
            "plan": plan.model_dump(mode="json"),
            "views": self._semantic_views(plan),
            "dimensions": self._semantic_dimension_documents(plan),
        }

    async def _run_semantic_plan(
        self,
        identity: Identity,
        plan: IntentPlan,
        *,
        tool: str,
        query: str,
        started: float,
    ) -> dict[str, Any]:
        repository = self._resolver.repository
        param_summary = {"query": query[:200], "plan_id": plan.plan_id}
        if not self._permissions.can_read_view(identity, plan.metric_urn):
            reason = f"视图不可见: {plan.metric_urn}"
            await self._write_audit(
                subject=identity.subject, tenant=identity.tenant, tool=tool,
                param_summary=param_summary, decision="deny", reason=reason,
                provenance_ids=[], duration_ms=self._elapsed_ms(started),
            )
            raise PermissionDeniedError(reason)
        moment = datetime.fromisoformat(plan.as_of)
        mappings = repository.mappings_for_metric(plan.metric_urn, moment)
        for mapping in mappings:
            if not self._permissions.can_read_asset(identity, mapping.asset_ref):
                reason = f"资产目录不可见: {mapping.asset_ref or plan.metric_urn}"
                await self._write_audit(
                    subject=identity.subject, tenant=identity.tenant, tool=tool,
                    param_summary=param_summary, decision="deny", reason=reason,
                    provenance_ids=[], duration_ms=self._elapsed_ms(started),
                )
                raise PermissionDeniedError(reason)
        if not self._permissions.can_read_mappings(identity, mappings):
            reason = f"列策略不可见: {plan.metric_urn}"
            await self._write_audit(
                subject=identity.subject, tenant=identity.tenant, tool=tool,
                param_summary=param_summary, decision="deny", reason=reason,
                provenance_ids=[], duration_ms=self._elapsed_ms(started),
            )
            raise PermissionDeniedError(reason)
        events = await self._visible_events(identity, "", moment)
        with mask_scope(identity):
            rows = await self._resolver.executor.execute(plan, events)
            masked = sorted(set(masked_columns()))
        provenance = sorted(
            {event_id for row in rows for event_id in row["event_ids"]}
        )
        self._plan_store.save(
            plan, tenant=identity.tenant, subject=identity.subject, result=rows
        )
        await self._write_audit(
            subject=identity.subject, tenant=identity.tenant, tool=tool,
            param_summary=param_summary, decision="allow", reason="",
            provenance_ids=provenance, duration_ms=self._elapsed_ms(started),
        )
        return {
            "plan": plan.model_dump(mode="json"),
            "result": rows,
            "provenance_ids": provenance,
            "masked_columns": masked,
            "views": self._semantic_views(plan),
            "dimensions": self._semantic_dimension_documents(plan),
        }

    async def run_semantic_query(
        self,
        query: str,
        auth_token: str | None = None,
        *,
        as_of: datetime | None = None,
        dimensions: list[str] | None = None,
        filters: list[Any] | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        identity = self._permissions.resolve(resolve_auth_token(auth_token))
        try:
            plan = self._resolver.compiler.compile(
                query,
                as_of=as_of,
                scopes=set(identity.scopes),
                dimensions=dimensions,
                filters=filters,
                limit=limit,
            )
        except PlatformError as exc:
            await self._write_audit(
                subject=identity.subject, tenant=identity.tenant,
                tool="semantic_query", param_summary={"query": query[:200]},
                decision="deny", reason=exc.message, provenance_ids=[],
                duration_ms=self._elapsed_ms(started),
            )
            raise
        return await self._run_semantic_plan(
            identity, plan, tool="semantic_query", query=query, started=started
        )

    async def replay_semantic_plan(
        self, plan_id: str, auth_token: str | None = None
    ) -> dict[str, Any]:
        started = time.perf_counter()
        identity = self._permissions.resolve(resolve_auth_token(auth_token))
        record = self._plan_store.get(plan_id, tenant=identity.tenant)
        if record is None:
            await self._write_audit(
                subject=identity.subject, tenant=identity.tenant,
                tool="semantic_replay", param_summary={"plan_id": plan_id},
                decision="deny", reason="语义计划不存在或不可见",
                provenance_ids=[], duration_ms=self._elapsed_ms(started),
            )
            raise PlatformError(
                f"语义计划不存在或不可见: {plan_id}", code="PLAN_NOT_FOUND"
            )
        stored_plan = record["plan"]
        as_of = datetime.fromisoformat(stored_plan["as_of"])
        dimensions = stored_plan.get("dimensions") or None
        from core.semantic_layer.compiler import QueryFilter

        stored_filters = [
            QueryFilter.model_validate(item)
            for item in stored_plan.get("filters") or []
        ] or None
        stored_limit = (
            stored_plan.get("ast", {}).get("parameters", {}).get("limit")
        )
        try:
            plan = self._resolver.compiler.compile(
                record["query"],
                as_of=as_of,
                scopes=set(identity.scopes),
                dimensions=dimensions,
                filters=stored_filters,
                limit=stored_limit,
            )
        except PlatformError as exc:
            await self._write_audit(
                subject=identity.subject, tenant=identity.tenant,
                tool="semantic_replay", param_summary={"plan_id": plan_id},
                decision="deny", reason=exc.message, provenance_ids=[],
                duration_ms=self._elapsed_ms(started),
            )
            raise
        if plan.plan_hash != stored_plan.get("plan_hash"):
            reason = "重放计划哈希与原始计划不一致"
            await self._write_audit(
                subject=identity.subject, tenant=identity.tenant,
                tool="semantic_replay", param_summary={"plan_id": plan_id},
                decision="deny", reason=reason, provenance_ids=[],
                duration_ms=self._elapsed_ms(started),
            )
            raise PlatformError(reason, code="PLAN_HASH_MISMATCH")
        return await self._run_semantic_plan(
            identity, plan, tool="semantic_replay",
            query=record["query"], started=started,
        )

    async def list_semantic_plans(
        self, auth_token: str | None = None
    ) -> list[dict[str, Any]]:
        identity = self._permissions.resolve(resolve_auth_token(auth_token))
        records = self._plan_store.list(tenant=identity.tenant)
        result: list[dict[str, Any]] = []
        for record in reversed(records):
            plan = record.get("plan", {})
            result.append(
                {
                    "plan_id": record["plan_id"],
                    "query": record.get("query", ""),
                    "metric_urn": plan.get("metric_urn", ""),
                    "action": plan.get("action", {}),
                    "ontology_version": plan.get("ontology_version", ""),
                    "created_at": record.get("created_at", ""),
                    "executions": [
                        {
                            "executed_at": item.get("executed_at", ""),
                            "subject": item.get("subject", ""),
                            "rows": item.get("rows", 0),
                        }
                        for item in record.get("executions", [])
                    ],
                    "plan": plan,
                }
            )
        return result

    async def get_semantic_plan(
        self, plan_id: str, auth_token: str | None = None
    ) -> dict[str, Any]:
        identity = self._permissions.resolve(resolve_auth_token(auth_token))
        record = self._plan_store.get(plan_id, tenant=identity.tenant)
        if record is None:
            raise PlatformError(
                f"语义计划不存在或不可见: {plan_id}", code="PLAN_NOT_FOUND"
            )
        return record

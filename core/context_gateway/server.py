"""FastMCP server：只注册契约白名单中的七个工具，禁止通用执行能力。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

try:
    from mcp.server.fastmcp import FastMCP
except ImportError:
    from mcp.server.mcpserver import MCPServer as FastMCP

from core.context_gateway.permissions import PermissionGateway
from core.context_gateway.service import GatewayService
from core.errors import PlatformError
from core.identity import IdentityProvider, identity_provider_from_env
from core.infra.factory import RuntimeComponents, build_runtime_components


class ContextGateway:
    def __init__(self, service: GatewayService, *, name: str = "domain-context-gateway") -> None:
        self.service = service
        self.mcp = FastMCP(name)
        self._register_tools()

    def _register_tools(self) -> None:
        service = self.service

        @self.mcp.tool()
        async def list_capabilities() -> dict[str, Any]:
            return await service.list_capabilities()

        @self.mcp.tool()
        async def search_context(
            query: str,
            as_of: str | None = None,
            token_budget: int = 4000,
        ) -> dict[str, Any]:
            parsed_as_of = (
                datetime.fromisoformat(as_of.replace("Z", "+00:00")) if as_of else None
            )
            return await service.search_context(
                query, as_of=parsed_as_of, token_budget=token_budget
            )

        @self.mcp.tool()
        async def get_fact(fact_id: str) -> dict[str, Any]:
            return await service.get_fact(fact_id)

        @self.mcp.tool()
        async def query_timeseries(
            entity_ref: dict[str, str],
            metric_urn: str,
            window: dict[str, str],
            granularity: str,
        ) -> dict[str, Any]:
            return await service.query_timeseries(
                entity_ref, metric_urn, window, granularity
            )

        @self.mcp.tool()
        async def describe_video(
            video_ref: str,
            time_range: dict[str, str] | None = None,
            granularity: str | None = None,
        ) -> dict[str, Any]:
            return await service.describe_video(
                video_ref, time_range=time_range, granularity=granularity
            )

        @self.mcp.tool()
        async def replay_trajectory(
            trace_id: str,
            step_range: dict[str, int] | None = None,
        ) -> dict[str, Any]:
            return await service.replay_trajectory(trace_id, step_range=step_range)

        @self.mcp.tool()
        async def explain_provenance(fact_id: str) -> dict[str, Any]:
            return await service.explain_provenance(fact_id)


def create_gateway(
    identity_provider: IdentityProvider | None = None,
    runtime: RuntimeComponents | None = None,
) -> ContextGateway:
    """组装运行时；生产缺组件时 fail-closed，开发环境使用内存实现。"""
    from core.adapter_sdk.health import AdapterHealthRegistry
    from core.compression.computer_use import TrajectoryCompressor
    from core.compression.video import VideoCompressor
    from core.governance import InjectionGuard, MetricsRegistry, TraceFeedbackLoop
    from core.governance.metrics_store import metrics_store_from_env
    from core.governance.payload_mask import PolicyAwarePayloadStore
    from core.semantic_layer import SemanticRepository, SemanticResolver
    from core.temporal_memory import InMemoryTemporalMemory

    components = runtime or build_runtime_components()
    provider = identity_provider or identity_provider_from_env()
    permissions = PermissionGateway(provider)
    payload_store = PolicyAwarePayloadStore(components.payload_store, permissions)
    resolver = SemanticResolver(SemanticRepository(), payload_store)
    if components.config.is_production:
        from core.infra.graphiti_factory import build_graphiti_memory

        temporal_memory = build_graphiti_memory(components.config.graphiti_url)
    else:
        temporal_memory = InMemoryTemporalMemory()
    from core.retrieval.runtime import (
        build_hybrid_retriever,
        retrieval_runtime_from_config,
    )

    retrieval_runtime = retrieval_runtime_from_config(components.config)
    retriever = build_hybrid_retriever(retrieval_runtime)
    health = AdapterHealthRegistry()
    service = GatewayService(
        event_store=components.event_store,
        permissions=permissions,
        audit=components.audit,
        semantic_resolver=resolver,
        temporal_memory=temporal_memory,
        video_compressor=VideoCompressor(
            payload_store,
            use_local_vus=components.config.video_backend == "vus",
        ),
        trajectory_compressor=TrajectoryCompressor(
            payload_store,
            use_local_opencua=components.config.cua_backend == "opencua",
        ),
        injection_guard=InjectionGuard(),
        trace_feedback=TraceFeedbackLoop(components.trace_store, temporal_memory),
        metrics_registry=MetricsRegistry(metrics_store_from_env()),
        health=health,
        retriever=retriever,
    )
    return ContextGateway(service)


async def bootstrap_gateway(
    identity_provider: IdentityProvider | None = None,
    runtime: RuntimeComponents | None = None,
) -> ContextGateway:
    """初始化审计表、灌入 payload、摄入夹具，得到可直接调用的网关。"""
    import json

    from adapters.business_system.fixture_adapter import FIXTURE_PATH, FixtureBusinessSystemAdapter
    from adapters.computer_use.fixture_adapter import TrajectoryFixtureAdapter
    from adapters.video.fixture_adapter import VideoFixtureAdapter

    gateway = create_gateway(identity_provider, runtime)
    await gateway.service.initialize()
    payload_store = gateway.service._resolver.payload_store
    if not hasattr(payload_store, "add"):
        raise PlatformError(
            "夹具引导仅支持可写入的 payload store，生产环境应走摄入管线",
            code="FIXTURE_BOOTSTRAP_UNSUPPORTED",
        )

    with FIXTURE_PATH.open(encoding="utf-8") as handle:
        fixture = json.load(handle)
    _register_mapping_assets(gateway, fixture)

    for record in fixture["records"]:
        event_id = record["event_id"]
        payload_store.add(
            f"s3://demo-bucket/raw/{event_id}.json",
            record.get("payload", {}),
        )

    for adapter in (VideoFixtureAdapter(), TrajectoryFixtureAdapter()):
        for ref, payload in adapter.payloads().items():
            payload_store.add(ref, payload)

    adapters = [FixtureBusinessSystemAdapter(), VideoFixtureAdapter(), TrajectoryFixtureAdapter()]
    count, ingest_errors = await gateway.service.ingest_all(adapters)
    if count == 0 or ingest_errors:
        raise PlatformError(
            f"夹具摄入失败: 事件 {count}, 错误 {len(ingest_errors)}",
            code="FIXTURE_INGEST_FAILED",
        )
    return gateway


def _register_mapping_assets(gateway: ContextGateway, fixture: dict[str, Any]) -> None:
    """夹具引导时把语义映射引用的资产登记进目录；运行时须走 Admin API 登记。"""
    from core.catalog import AssetKind, AssetRecord, Namespace

    catalog = gateway.service._permissions._asset_catalog
    tenants = sorted(
        {str(record.get("tenant") or "acme") for record in fixture["records"]}
    )
    for tenant in tenants:
        for mapping in gateway.service._resolver.repository.mappings:
            if not mapping.asset_ref:
                continue
            if catalog.get(mapping.asset_ref, tenant=tenant) is not None:
                continue
            catalog.register(
                AssetRecord(
                    namespace=Namespace.parse(mapping.asset_ref),
                    kind=AssetKind.TABLE,
                    owner="platform",
                    fields={mapping.source_field: mapping.transform},
                ),
                tenant=tenant,
            )

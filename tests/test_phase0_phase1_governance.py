"""Phase 0/1 治理缺口回归：默认持久化、策略文件化、血缘落盘、标签 ABAC、Tracing 诊断字段。"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import core.admin_api.app as admin_app_module
from core.admin_api.app import create_admin_app
from core.catalog import AssetCatalog, AssetKind, AssetRecord, Namespace
from core.contract_validation import validate
from core.context_gateway import bootstrap_gateway
from core.errors import ContractViolationError, PlatformError
from core.governance import AgentTraceV2
from core.governance.data_policy import DataPolicyStore
from core.governance.policy_store import PolicyStore
from core.identity import Identity, StaticIdentityProvider
from core.infra.config import RuntimeConfig
from core.infra.factory import build_runtime_components
from core.models import ACL, EntityRef, SourceProvenance, SourceType, UnifiedEvent
from core.semantic_layer import SemanticRepository, SemanticResolver
from core.semantic_layer.lineage_store import ResolvedFactStore


def _event(event_id: str) -> UnifiedEvent:
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    return UnifiedEvent(
        event_id=event_id,
        source_id="test:source",
        source_type=SourceType.BUSINESS_SYSTEM,
        event_time=now,
        ingest_time=now,
        entity_ref=EntityRef(type="order", id="order-x"),
        payload_schema="urn:schema:order:v1",
        payload_ref="file://test.json",
        semantic_tags=["订单"],
        provenance=SourceProvenance(
            adapter="test", connector_version="1", upstream_cursor="c"
        ),
        acl=ACL(tenant="acme", scopes=["sales:read"]),
    )


async def test_default_runtime_persists_without_explicit_data_dir(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PLATFORM_DATA_DIR", raising=False)
    monkeypatch.delenv("PLATFORM_ENV", raising=False)

    first = build_runtime_components(RuntimeConfig.from_env())
    await first.event_store.append(_event("01JQ0000000000000000000101"))
    first.payload_store.add("file://test.json", {"amount": 7})

    second = build_runtime_components(RuntimeConfig.from_env())
    found = await second.event_store.search(tenant="acme", query="", as_of=None, limit=10)
    assert any(event.event_id == "01JQ0000000000000000000101" for event in found)
    assert (await second.payload_store.load("file://test.json"))["amount"] == 7
    assert (tmp_path / ".runtime" / "data" / "events.db").exists()


def test_missing_policy_file_fails_closed_and_repo_file_defines_policies(tmp_path: Path):
    with pytest.raises(ContractViolationError):
        PolicyStore(tmp_path / "missing.yaml").load()

    policies = PolicyStore().load()
    assert "urn:metric:order_amount:v1" in policies["sales:read"]
    assert "urn:metric:event_observed:v1" in policies["sales:read"]


def test_admin_sources_persist_across_app_restart(gateway, monkeypatch):
    monkeypatch.setenv("PLATFORM_PASSWORD_JWT_SECRET", "test-secret-with-32-bytes-minimum-length!")
    headers = {"X-Auth-Token": "token-admin"}
    first = TestClient(create_admin_app(gateway))
    created = first.post(
        "/api/v1/sources",
        headers=headers,
        json={"id": "kafka:orders", "type": "business_system", "health": "ok"},
    )
    assert created.status_code == 201

    second = TestClient(create_admin_app(gateway))
    listed = second.get("/api/v1/sources", headers=headers)
    assert listed.status_code == 200
    assert any(item["id"] == "kafka:orders" for item in listed.json())

    updated = second.patch(
        "/api/v1/sources/kafka:orders", headers=headers, json={"health": "degraded"}
    )
    assert updated.json()["health"] == "degraded"
    assert second.delete("/api/v1/sources/kafka:orders", headers=headers).status_code == 204
    assert second.get("/api/v1/sources", headers=headers).json() == []


async def test_resolver_lineage_survives_resolver_recreation(gateway, tmp_path: Path):
    repository = SemanticRepository()
    payload_store = gateway.service._resolver.payload_store
    events = await gateway.service._store.search(
        tenant="acme", query="订单", as_of=None, limit=20
    )
    as_of = max(event.event_time for event in events)
    path = tmp_path / "lineage.db"

    first = SemanticResolver(
        repository, payload_store, ResolvedFactStore(path)
    )
    resolved = await first.resolve(events, "订单金额", as_of)
    assert resolved
    fact_id = resolved[0].fact.fact_id

    second = SemanticResolver(
        repository, payload_store, ResolvedFactStore(path)
    )
    reloaded = second.get(fact_id)
    assert reloaded is not None
    assert reloaded.metric.metric_urn == "urn:metric:order_amount:v1"
    assert reloaded.mappings[0].asset_ref == "analytics.sales.orders"
    assert reloaded.fact.value == resolved[0].fact.value


def _asset(tags: list[str]) -> AssetRecord:
    return AssetRecord(
        namespace=Namespace.parse("analytics.sales.orders"),
        kind=AssetKind.TABLE,
        owner="data-team",
        tags=tags,
    )


def test_unregistered_asset_is_denied_and_tag_abac_applies(tmp_path: Path):
    from opentelemetry import trace  # noqa: F401 - 确保 OTel 可导入

    from core.context_gateway.permissions import PermissionGateway

    provider = StaticIdentityProvider(
        {
            "t": Identity(
                subject="u",
                tenant="acme",
                scopes=frozenset({"sales:read"}),
            )
        }
    )
    catalog = AssetCatalog(tmp_path / "catalog.json")
    policy_store = PolicyStore(tmp_path / "policies.yaml")
    policy_store.replace({"sales:read": ["urn:metric:order_amount:v1"]})
    data_policy = DataPolicyStore(tmp_path / "data_policies.yaml")
    data_policy.replace({"sales:read": {"deny_tags": ["pii"]}})
    permissions = PermissionGateway(
        provider,
        policy_store=policy_store,
        data_policy_store=data_policy,
        asset_catalog=catalog,
    )
    identity = permissions.resolve("t")
    assert permissions.can_read_asset(identity, "analytics.sales.orders") is False

    catalog.register(_asset(["pii"]), tenant="acme")
    assert permissions.can_read_asset(identity, "analytics.sales.orders") is False

    data_policy.replace({"sales:read": {"require_tags": ["approved"]}})
    catalog.register(_asset([]), tenant="acme")
    assert permissions.can_read_asset(identity, "analytics.sales.orders") is False

    catalog.register(_asset(["approved"]), tenant="acme")
    assert permissions.can_read_asset(identity, "analytics.sales.orders") is True


async def test_trace_v2_carries_plan_result_and_root_cause(gateway):
    await gateway.service.search_context("订单金额", "token-sales-read")
    traces = await gateway.service._trace_feedback.traces_v2(
        tenant="acme", tool="search_context"
    )
    ok_trace = traces[-1]
    validate(ok_trace.model_dump(mode="json"), "agent_trace_v2.schema.json")
    assert ok_trace.plan["intent"] == "订单金额"
    assert ok_trace.result["status"] == "ok"
    assert ok_trace.result["fact_count"] >= 1
    assert ok_trace.root_cause == ""

    with pytest.raises(PlatformError):
        await gateway.service.search_context("订单金额", "token-sales-read", token_budget=0)
    denied = (await gateway.service._trace_feedback.traces_v2(
        tenant="acme", tool="search_context"
    ))[-1]
    validate(denied.model_dump(mode="json"), "agent_trace_v2.schema.json")
    assert denied.result["status"] == "denied"
    assert "token_budget" in denied.root_cause


async def test_bootstrap_registers_semantic_assets_for_acl(gateway):
    assert gateway.service._permissions.can_read_asset(
        Identity(subject="u", tenant="acme", scopes=frozenset({"sales:read"})),
        "analytics.sales.orders",
    )
    assert not gateway.service._permissions.can_read_asset(
        Identity(subject="u", tenant="acme", scopes=frozenset({"sales:read"})),
        "analytics.sales.unknown",
    )


async def test_repeated_bootstrap_is_idempotent_on_persistent_store(gateway):
    await bootstrap_gateway()
    events = await gateway.service._store.search(
        tenant="acme", query="video", as_of=None, limit=200
    )
    assert len(events) == 60

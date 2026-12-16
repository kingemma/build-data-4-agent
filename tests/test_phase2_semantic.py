"""Phase 2（AI-Ready 语义层）：本体版本化、确定性编译器、参数化 AST、受控执行与计划回放。"""

from __future__ import annotations

import shutil
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import core.admin_api.app as admin_app_module
from core.admin_api.app import create_admin_app
from core.context_gateway import bootstrap_gateway
from core.errors import (
    AmbiguousQueryError,
    ContractViolationError,
    PermissionDeniedError,
    PlatformError,
)
from core.governance.data_policy import DataPolicyStore
from core.governance.policy_store import PolicyStore
from core.identity import Identity, StaticIdentityProvider
from core.models import (
    ACL,
    EntityRef,
    SourceProvenance,
    SourceType,
    UnifiedEvent,
    new_ulid,
)
from core.semantic_layer import (
    ControlledQueryExecutor,
    InMemoryPayloadStore,
    SemanticCompiler,
    SemanticPlanStore,
    SemanticRepository,
)
from core.semantic_layer.repository import SEMANTICS_DIR

AS_OF = datetime(2026, 12, 15, tzinfo=timezone.utc)


def _copy_repository(tmp_path: Path) -> SemanticRepository:
    semantics_dir = tmp_path / "semantics"
    shutil.copytree(SEMANTICS_DIR, semantics_dir)
    return SemanticRepository(semantics_dir)


def test_ontology_and_views_are_declarative(tmp_path: Path):
    repository = SemanticRepository()
    ontology = repository.ontology
    assert ontology.version == "1.0.0"
    assert {entity.entity_type for entity in ontology.entities} == {"order", "device"}
    order = ontology.entity("order")
    assert order is not None
    assert {"order_id", "amount", "is_anomaly", "region"}.issubset(
        {attribute.name for attribute in order.attributes}
    )
    assert "urn:metric:order_amount:v1" in order.metric_urns
    assert any(relation.name == "order_fulfillment_device" for relation in ontology.relations)
    assert {rule.kind for rule in ontology.rules} == {"disambiguation", "validation"}
    assert {action.operation for action in ontology.actions} == {
        "aggregate", "aggregate_by_dimension", "trend",
    }
    assert repository.dimension("region").source_field == "region"
    views = repository.views_for_metric("urn:metric:order_amount:v1", {"sales:read"})
    assert [view.view_urn for view in views] == ["urn:view:sales_overview:v1"]


def test_ontology_publish_requires_new_version_and_archives(tmp_path: Path):
    repository = _copy_repository(tmp_path)
    document = repository.ontology.model_dump(mode="json")
    document["version"] = "1.1.0"
    document["description"] = "扩展本体"
    published = repository.publish_ontology(document)
    assert published.version == "1.1.0"
    assert repository.ontology.version == "1.1.0"

    archived = repository.ontology_version("1.0.0")
    assert archived is not None and archived.version == "1.0.0"
    versions = repository.ontology_versions()
    assert [item["version"] for item in versions] == ["1.0.0", "1.1.0"]
    assert [item["active"] for item in versions] == [False, True]

    with pytest.raises(ContractViolationError):
        repository.publish_ontology(document)
    lower = {**document, "version": "1.0.1"}
    with pytest.raises(ContractViolationError):
        repository.publish_ontology(lower)

    reloaded = SemanticRepository(repository._dir)
    assert reloaded.ontology.version == "1.1.0"
    assert reloaded.ontology.description == "扩展本体"


def test_ontology_validation_rejects_orphan_references(tmp_path: Path):
    repository = _copy_repository(tmp_path)
    base = repository.ontology.model_dump(mode="json")
    base["version"] = "1.1.0"

    bad_metric = repository.ontology.model_dump(mode="json")
    bad_metric["version"] = "1.1.0"
    bad_metric["entities"][0]["metric_urns"].append("urn:metric:missing:v1")
    with pytest.raises(ContractViolationError):
        repository.publish_ontology(bad_metric)

    bad_relation = repository.ontology.model_dump(mode="json")
    bad_relation["version"] = "1.1.0"
    bad_relation["relations"][0]["to_entity"] = "ghost"
    with pytest.raises(ContractViolationError):
        repository.publish_ontology(bad_relation)

    bad_rule = repository.ontology.model_dump(mode="json")
    bad_rule["version"] = "1.1.0"
    bad_rule["rules"][0]["then"]["metric_urn"] = "urn:metric:ghost:v1"
    with pytest.raises(ContractViolationError):
        repository.publish_ontology(bad_rule)


def test_deterministic_compile_disambiguates_with_ontology():
    compiler = SemanticCompiler(SemanticRepository())
    first = compiler.compile("按区域订单金额", as_of=AS_OF, scopes={"sales:read"})
    second = compiler.compile("按区域订单金额", as_of=AS_OF, scopes={"sales:read"})
    assert first.plan_id == second.plan_id == f"plan-{first.plan_hash[:16]}"
    assert first.model_dump() == second.model_dump()
    assert first.metric_urn == "urn:metric:order_amount:v1"
    assert first.entity_type == "order"
    assert first.dimensions == ["region"]
    assert first.action["operation"] == "aggregate_by_dimension"
    assert first.views == ["urn:view:sales_overview:v1"]
    assert first.explanation
    assert all(item.passed for item in first.validations)
    assert any(node.kind == "group_by" for node in first.ast.nodes)

    device = compiler.compile("设备在线率", as_of=AS_OF)
    assert device.metric_urn == "urn:metric:device_online_rate:v1"
    order_rate = compiler.compile("订单的率", as_of=AS_OF)
    assert order_rate.metric_urn == "urn:metric:order_anomaly_rate:v1"

    with pytest.raises(AmbiguousQueryError) as ambiguous:
        compiler.compile("率是多少", as_of=AS_OF)
    assert set(ambiguous.value.candidates) == {
        "urn:metric:order_anomaly_rate:v1",
        "urn:metric:device_online_rate:v1",
    }
    with pytest.raises(PlatformError) as unresolved:
        compiler.compile("无关提问", as_of=AS_OF)
    assert unresolved.value.code == "UNRESOLVED_METRIC"


def test_compile_builds_parameterized_ast_filters_and_actions():
    compiler = SemanticCompiler(SemanticRepository())
    plan = compiler.compile("华东区订单金额趋势", as_of=AS_OF)
    assert plan.action["operation"] == "trend"
    assert plan.filters and plan.filters[0].field == "region"
    assert plan.filters[0].value == "华东区"
    filter_node = next(node for node in plan.ast.nodes if node.kind == "filter")
    assert filter_node.value_param in plan.ast.parameters
    assert plan.ast.parameters[filter_node.value_param] == "华东区"
    aggregate = next(node for node in plan.ast.nodes if node.kind == "aggregate")
    assert aggregate.field == "amount"
    assert aggregate.metric_urn == "urn:metric:order_amount:v1"
    assert "limit" in plan.ast.parameters
    limit_node = next(node for node in plan.ast.nodes if node.kind == "limit")
    assert limit_node.value_param == "limit"

    view_plan = compiler.compile("销售总览订单金额", as_of=AS_OF, scopes={"sales:read"})
    assert view_plan.matched_view == "urn:view:sales_overview:v1"
    assert view_plan.dimensions == ["region", "day"]


def test_join_path_compiled_and_missing_path_fails_closed(tmp_path: Path):
    compiler = SemanticCompiler(_copy_repository(tmp_path / "cases"))
    plan = compiler.compile("订单金额", as_of=AS_OF, dimensions=["device_id"])
    assert plan.join_path
    assert plan.join_path[0].relation == "order_fulfillment_device"
    assert plan.join_path[0].from_entity == "device"
    assert plan.join_path[0].to_entity == "order"
    assert any(node.kind == "join" for node in plan.ast.nodes)

    repository = _copy_repository(tmp_path / "no-path")
    document = repository.ontology.model_dump(mode="json")
    document["version"] = "1.1.0"
    document["relations"] = []
    repository.publish_ontology(document)
    with pytest.raises(PlatformError) as exc:
        SemanticCompiler(repository).compile(
            "订单金额", as_of=AS_OF, dimensions=["device_id"]
        )
    assert exc.value.code == "JOIN_PATH_NOT_FOUND"


def test_validation_failure_before_mapping_valid_from():
    compiler = SemanticCompiler(SemanticRepository())
    with pytest.raises(PlatformError) as exc:
        compiler.compile(
            "订单金额", as_of=datetime(2025, 1, 1, tzinfo=timezone.utc)
        )
    assert exc.value.code == "ONTOLOGY_VALIDATION_FAILED"


async def test_controlled_executor_joins_ontology_relation(tmp_path: Path):
    repository = _copy_repository(tmp_path)
    repository.upsert_dimension(
        {
            "name": "device_online",
            "display_name": "设备在线",
            "entity_type": "device",
            "source_field": "is_online",
            "kind": "categorical",
            "allowed_values": [],
            "description": "设备是否在线",
        }
    )
    compiler = SemanticCompiler(repository)
    plan = compiler.compile("订单金额", as_of=AS_OF, dimensions=["device_online"])
    assert plan.join_path

    payloads = InMemoryPayloadStore()
    payloads.add(
        "s3://t/order.json",
        {"order_id": "o1", "amount": 100.0, "device_id": "d1"},
    )
    payloads.add(
        "s3://t/device.json",
        {"device_id": "d1", "is_online": True},
    )
    event_time = datetime(2026, 12, 1, 10, tzinfo=timezone.utc)
    order_event = UnifiedEvent(
        event_id=new_ulid(),
        source_id="test:orders",
        source_type=SourceType.BUSINESS_SYSTEM,
        event_time=event_time,
        ingest_time=event_time,
        entity_ref=EntityRef(type="order", id="o1"),
        payload_schema="urn:schema:order:v1",
        payload_ref="s3://t/order.json",
        provenance=SourceProvenance(
            adapter="test", connector_version="1.0.0", upstream_cursor="0"
        ),
        acl=ACL(tenant="acme", scopes=["sales:read"]),
    )
    device_event = UnifiedEvent(
        event_id=new_ulid(),
        source_id="test:devices",
        source_type=SourceType.TIMESERIES,
        event_time=event_time,
        ingest_time=event_time,
        entity_ref=EntityRef(type="device", id="d1"),
        payload_schema="urn:schema:device:v1",
        payload_ref="s3://t/device.json",
        provenance=SourceProvenance(
            adapter="test", connector_version="1.0.0", upstream_cursor="0"
        ),
        acl=ACL(tenant="acme", scopes=["timeseries:read"]),
    )
    rows = await ControlledQueryExecutor(repository, payloads).execute(
        plan, [order_event, device_event]
    )
    assert rows == [
        {"group": {"device_online": "True"}, "value": 100.0, "event_ids": [order_event.event_id]}
    ]


async def test_gateway_search_context_uses_filters_and_dimensions(gateway):
    filtered = await gateway.service.search_context("华东区订单金额", "token-sales-read")
    fact = next(
        item for item in filtered["facts"]
        if item["metric_urn"] == "urn:metric:order_amount:v1"
    )
    assert fact["value"] == 21800.0
    assert len(fact["provenance"]) == 2
    assert set(fact["provenance"]) == {
        "01JQ0000000000000000000001", "01JQ0000000000000000000002"
    }

    grouped = await gateway.service.search_context("按区域订单金额", "token-sales-read")
    grouped_facts = [
        item for item in grouped["facts"]
        if item["metric_urn"] == "urn:metric:order_amount:v1"
    ]
    assert len(grouped_facts) == 2
    values = {fact["value"]: fact for fact in grouped_facts}
    assert set(values) == {21800.0, 15500.0}
    assert "区域=华东区" in values[21800.0]["claim"]
    assert "区域=北美区" in values[15500.0]["claim"]

    with pytest.raises(AmbiguousQueryError):
        await gateway.service.search_context("率是多少", "token-sales-read")
    audit = await gateway.service._audit.query(tenant="acme")
    assert any(
        row["tool"] == "search_context"
        and row["decision"] == "deny"
        and "候选指标" in row["reason"]
        for row in audit
    )


def test_metric_and_view_versioning(tmp_path: Path):
    repository = _copy_repository(tmp_path)
    created = repository.create_metric_version(
        "urn:metric:order_count:v1",
        {"aggregation": "sum", "field": "amount", "display_name": "订单成交总额"},
    )
    assert created.metric_urn == "urn:metric:order_count:v2"
    assert created.aggregation == "sum"
    assert repository.metric("urn:metric:order_count:v1") is not None
    assert [metric.metric_urn for metric in repository.metric_versions("urn:metric:order_count:v1")] == [
        "urn:metric:order_count:v2",
        "urn:metric:order_count:v1",
    ]
    assert repository.resolve_metric("订单量").metric_urn == "urn:metric:order_count:v2"
    later = datetime(2030, 1, 1, tzinfo=timezone.utc)
    cloned = repository.mappings_for_metric("urn:metric:order_count:v2", later)
    assert cloned and cloned[0].source_field == "amount" and cloned[0].transform == "sum"
    with pytest.raises(ContractViolationError):
        repository.create_metric_version("urn:metric:order_count:v1", {"unknown": 1})

    with pytest.raises(ContractViolationError):
        repository.upsert_view(
            {
                "view_urn": "urn:view:sales_overview:v1",
                "display_name": "销售总览",
                "metrics": ["urn:metric:order_count:v1"],
                "dimensions": ["region"],
                "scopes": ["sales:read"],
            }
        )
    viewed = repository.upsert_view(
        {
            "view_urn": "urn:view:sales_overview:v1",
            "display_name": "销售总览（改）",
        }
    )
    assert viewed.display_name == "销售总览（改）"
    v2 = repository.create_view_version(
        "urn:view:sales_overview:v1",
        {"metrics": ["urn:metric:order_count:v2"], "dimensions": ["region"]},
    )
    assert v2.view_urn == "urn:view:sales_overview:v2"
    assert repository.views_for_metric("urn:metric:order_count:v2")[0].view_urn == (
        "urn:view:sales_overview:v2"
    )

    with pytest.raises(ContractViolationError):
        repository.upsert_dimension(
            {
                "name": "region",
                "display_name": "区域",
                "entity_type": "order",
                "source_field": "region_code",
                "kind": "categorical",
                "allowed_values": [],
            }
        )


async def test_semantic_plan_store_isolated_by_tenant(tmp_path: Path):
    repository = _copy_repository(tmp_path / "repo")
    plan = SemanticCompiler(repository).compile("订单金额", as_of=AS_OF)
    store = SemanticPlanStore(tmp_path / "plans.json")
    store.save(plan, tenant="acme", subject="analyst", result=[{"group": {}, "value": 1.0, "event_ids": []}])
    assert store.get(plan.plan_id, tenant="acme") is not None
    assert store.get(plan.plan_id, tenant="beta") is None
    assert store.list(tenant="beta") == []


@pytest.fixture
async def admin_env(gateway, tmp_path: Path, monkeypatch):
    semantics_dir = tmp_path / "semantics"
    shutil.copytree(SEMANTICS_DIR, semantics_dir)
    repository = SemanticRepository(semantics_dir)
    monkeypatch.setattr(gateway.service._resolver, "_repository", repository)
    config_dir = tmp_path / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    policy_path = config_dir / "policies.yaml"
    policy_path.write_text(
        'version: "1.0.0"\npolicies:\n  sales:read: ["*"]\n'
        '  admin:read: ["*"]\n  admin:write: ["*"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        admin_app_module, "PolicyStore", lambda: PolicyStore(policy_path)
    )
    data_policy_path = config_dir / "data_policies.yaml"
    data_policy_path.write_text('version: "1.0.0"\npolicies: {}\n', encoding="utf-8")
    real_data_policy = DataPolicyStore
    monkeypatch.setattr(
        admin_app_module,
        "DataPolicyStore",
        lambda *args, **kwargs: real_data_policy(data_policy_path),
    )
    client = TestClient(create_admin_app(gateway))
    yield gateway, client, repository, semantics_dir
    await gateway.service._audit.close()


def test_admin_ontology_versions_api(admin_env):
    gateway, client, repository, _ = admin_env
    headers = {"X-Auth-Token": "token-admin"}

    ontology = client.get("/api/v1/ontology", headers=headers)
    assert ontology.status_code == 200
    body = ontology.json()
    assert body["ontology"]["version"] == "1.0.0"
    assert {entity["entity_type"] for entity in body["ontology"]["entities"]} == {
        "order", "device",
    }
    assert body["views"] and body["dimensions"]

    document = body["ontology"]
    document["version"] = "1.1.0"
    document["description"] = "管理员发布的本体版本"
    published = client.post(
        "/api/v1/ontology/versions", headers=headers, json=document
    )
    assert published.status_code == 201
    assert published.json()["ontology"]["version"] == "1.1.0"
    assert repository.ontology.version == "1.1.0"

    again = client.post("/api/v1/ontology/versions", headers=headers, json=document)
    assert again.status_code == 400

    versions = client.get("/api/v1/ontology/versions", headers=headers).json()
    assert [item["version"] for item in versions] == ["1.0.0", "1.1.0"]
    old = client.get("/api/v1/ontology/versions/1.0.0", headers=headers)
    assert old.status_code == 200 and old.json()["version"] == "1.0.0"
    assert client.get("/api/v1/ontology/versions/9.9.9", headers=headers).status_code == 404


def test_admin_semantic_compile_query_replay_and_versions(admin_env):
    gateway, client, repository, semantics_dir = admin_env
    headers = {"X-Auth-Token": "token-admin"}
    data_headers = {"X-Auth-Token": "token-sales-read"}
    as_of = "2026-12-15T00:00:00Z"

    compiled = client.post(
        "/api/v1/semantic/compile",
        headers=data_headers,
        json={"query": "按区域订单金额", "as_of": as_of},
    )
    assert compiled.status_code == 200
    first_plan = compiled.json()["plan"]
    assert first_plan["plan_id"].startswith("plan-")
    assert first_plan["dimensions"] == ["region"]
    assert first_plan["validations"]
    assert compiled.json()["views"][0]["view_urn"] == "urn:view:sales_overview:v1"

    compiled_again = client.post(
        "/api/v1/semantic/compile",
        headers=data_headers,
        json={"query": "按区域订单金额", "as_of": as_of},
    ).json()["plan"]
    assert compiled_again["plan_id"] == first_plan["plan_id"]

    queried = client.post(
        "/api/v1/semantic/query",
        headers=data_headers,
        json={"query": "按区域订单金额", "as_of": as_of},
    )
    assert queried.status_code == 200
    body = queried.json()
    values = sorted(row["value"] for row in body["result"])
    assert values == [15500.0, 21800.0]
    assert body["provenance_ids"]
    assert body["plan"]["plan_id"] == first_plan["plan_id"]

    plans = client.get("/api/v1/semantic/plans", headers=data_headers)
    assert plans.status_code == 200
    assert any(record["plan_id"] == first_plan["plan_id"] for record in plans.json())
    detail = client.get(
        f"/api/v1/semantic/plans/{first_plan['plan_id']}", headers=data_headers
    )
    assert detail.status_code == 200
    assert detail.json()["executions"]

    replay = client.post(
        f"/api/v1/semantic/plans/{first_plan['plan_id']}/replay", headers=data_headers
    )
    assert replay.status_code == 200
    assert sorted(row["value"] for row in replay.json()["result"]) == [15500.0, 21800.0]
    assert len(
        client.get(
            f"/api/v1/semantic/plans/{first_plan['plan_id']}", headers=data_headers
        ).json()["executions"]
    ) == 2
    assert client.post(
        "/api/v1/semantic/plans/plan-missing/replay", headers=data_headers
    ).status_code == 404

    ambiguous = client.post(
        "/api/v1/semantic/query",
        headers=data_headers,
        json={"query": "率是多少", "as_of": as_of},
    )
    assert ambiguous.status_code == 400
    assert "候选指标" in ambiguous.json()["detail"]

    created = client.post(
        "/api/v1/metrics/urn:metric:order_count:v1/versions",
        headers=headers,
        json={"aggregation": "sum", "field": "amount"},
    )
    assert created.status_code == 201
    assert created.json()["created"]["metric_urn"] == "urn:metric:order_count:v2"
    versions = client.get(
        "/api/v1/metrics/urn:metric:order_count:v1/versions", headers=headers
    )
    assert versions.status_code == 200
    assert [item["metric_urn"] for item in versions.json()["versions"]] == [
        "urn:metric:order_count:v2", "urn:metric:order_count:v1",
    ]
    assert (semantics_dir / "metrics.yaml").read_text(encoding="utf-8").count(
        "urn:metric:order_count:v2"
    ) >= 1

    new_dimension = client.post(
        "/api/v1/dimensions",
        headers=headers,
        json={
            "name": "channel",
            "display_name": "渠道",
            "entity_type": "order",
            "source_field": "channel",
            "kind": "categorical",
            "allowed_values": ["线上", "线下"],
        },
    )
    assert new_dimension.status_code == 200
    invalid_dimension = client.post(
        "/api/v1/dimensions",
        headers=headers,
        json={
            "name": "channel",
            "display_name": "渠道",
            "entity_type": "order",
            "source_field": "channel_code",
            "kind": "categorical",
            "allowed_values": [],
        },
    )
    assert invalid_dimension.status_code == 400

    views = client.get("/api/v1/metric-views", headers=headers)
    assert views.status_code == 200
    assert len(views.json()["views"]) == 2
    updated = client.put(
        "/api/v1/metric-views",
        headers=headers,
        json={
            "view_urn": "urn:view:sales_overview:v1",
            "display_name": "销售总览更新",
        },
    )
    assert updated.status_code == 200
    assert updated.json()["display_name"] == "销售总览更新"
    bad_view = client.put(
        "/api/v1/metric-views",
        headers=headers,
        json={
            "view_urn": "urn:view:sales_overview:v1",
            "metrics": ["urn:metric:order_count:v1"],
        },
    )
    assert bad_view.status_code == 400
    view_v2 = client.post(
        "/api/v1/metric-views/urn:view:sales_overview:v1/versions",
        headers=headers,
        json={"metrics": ["urn:metric:order_count:v2"], "dimensions": ["region"]},
    )
    assert view_v2.status_code == 201
    assert view_v2.json()["view_urn"] == "urn:view:sales_overview:v2"


async def test_semantic_query_enforces_policy_and_masks(gateway, tmp_path: Path):
    policy_path = tmp_path / "policies.yaml"
    policy_path.write_text(
        'version: "1.0.0"\npolicies:\n  sales:read: ["urn:metric:order_count:v1"]\n',
        encoding="utf-8",
    )
    gateway.service._permissions._policy_store = PolicyStore(policy_path)
    with pytest.raises(PermissionDeniedError):
        await gateway.service.run_semantic_query("订单金额", "token-sales-read", as_of=AS_OF)
    audit = await gateway.service._audit.query(tenant="acme")
    assert any(
        row["tool"] == "semantic_query"
        and row["decision"] == "deny"
        and "视图不可见" in row["reason"]
        for row in audit
    )

    policy_path.write_text(
        'version: "1.0.0"\npolicies:\n  sales:read: ["*"]\n', encoding="utf-8"
    )
    data_policy_path = tmp_path / "data_policies.yaml"
    data_policy_path.write_text(
        'version: "1.0.0"\npolicies:\n  sales:read:\n'
        '    columns:\n      analytics.sales.orders:\n        mask: [amount]\n',
        encoding="utf-8",
    )
    gateway.service._permissions._data_policy_store = DataPolicyStore(data_policy_path)
    result = await gateway.service.run_semantic_query(
        "订单金额", "token-sales-read", as_of=AS_OF
    )
    assert result["masked_columns"] == ["analytics.sales.orders.amount"]
    assert result["result"][0]["value"] == 0.0

    with pytest.raises(PlatformError):
        await gateway.service.run_semantic_query(
            "订单金额", "token-no-scope", as_of=AS_OF
        )

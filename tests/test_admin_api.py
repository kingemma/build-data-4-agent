"""Admin API 与 MCP 共享权限网关：无令牌拒绝，指标/审计/轨迹可读。"""

from __future__ import annotations

import shutil
from pathlib import Path

import yaml
from fastapi.testclient import TestClient

import core.admin_api.app as admin_app_module
from core.admin_api.app import create_admin_app
from core.contract_validation import validate
from core.governance.data_policy import DataPolicyStore
from core.governance.policy_store import PolicyStore
from core.semantic_layer.repository import SEMANTICS_DIR, SemanticRepository


def test_admin_endpoints_require_token(gateway, tmp_path, monkeypatch):
    client = _isolated_client(gateway, tmp_path, monkeypatch)
    assert client.get("/api/v1/evaluations").status_code == 401
    response = client.get(
        "/api/v1/metrics", headers={"X-Auth-Token": "token-sales-read"}
    )
    assert response.status_code == 403


def test_admin_endpoints_return_data(gateway, tmp_path, monkeypatch):
    client = _isolated_client(gateway, tmp_path, monkeypatch)
    headers = {"X-Auth-Token": "token-admin"}

    response = client.get("/api/v1/evaluations", headers=headers)
    assert response.status_code == 200
    assert len(response.json()["metrics"]) == 5

    metrics = client.get("/api/v1/metrics", headers=headers)
    assert metrics.status_code == 200
    assert metrics.json()

    lineage = client.get(
        "/api/v1/metrics/urn:metric:order_amount:v1/lineage", headers=headers
    )
    assert lineage.status_code == 200
    assert lineage.json()["mappings"][0]["source_field"] == "amount"

    openapi = client.get("/openapi.json")
    assert openapi.status_code == 200
    assert "/api/v1/evaluations" in openapi.json()["paths"]


def test_admin_api_accepts_bearer_token(gateway, tmp_path, monkeypatch):
    client = _isolated_client(gateway, tmp_path, monkeypatch)
    response = client.get(
        "/api/v1/evaluations", headers={"Authorization": "Bearer token-admin"}
    )
    assert response.status_code == 200
    assert len(response.json()["metrics"]) == 5


def _isolated_client(gateway, tmp_path: Path, monkeypatch) -> TestClient:
    """把写入型接口指向临时 YAML，避免测试改写仓库定义。"""
    semantics_dir = tmp_path / "semantics"
    shutil.copytree(SEMANTICS_DIR, semantics_dir)
    repository = SemanticRepository(semantics_dir)
    monkeypatch.setattr(gateway.service._resolver, "_repository", repository)
    policy_path = tmp_path / "config" / "policies.yaml"
    monkeypatch.setattr(admin_app_module, "PolicyStore", lambda: PolicyStore(policy_path))
    data_policy_path = tmp_path / "config" / "data_policies.yaml"
    data_policy_path.parent.mkdir(parents=True, exist_ok=True)
    if not data_policy_path.exists():
        data_policy_path.write_text(
            yaml.safe_dump({"version": "1.0.0", "policies": {}}, allow_unicode=True),
            encoding="utf-8",
        )
    real_data_policy_store = DataPolicyStore
    monkeypatch.setattr(
        admin_app_module,
        "DataPolicyStore",
        lambda *args, **kwargs: real_data_policy_store(data_policy_path),
    )
    return TestClient(create_admin_app(gateway))


def test_admin_api_manages_data_policies(gateway, tmp_path, monkeypatch):
    client = _isolated_client(gateway, tmp_path, monkeypatch)
    headers = {"X-Auth-Token": "token-admin"}

    before = client.get("/api/v1/data-policies", headers=headers)
    assert before.status_code == 200
    assert before.json()["policies"] == {}

    payload = {
        "policies": {
            "sales:read": {
                "rows": [{"field": "region", "allowed_values": ["华东区"]}],
                "columns": {"analytics.sales.orders": {"deny": ["amount"]}}
            }
        }
    }
    saved = client.patch("/api/v1/data-policies", headers=headers, json=payload)
    assert saved.status_code == 200
    assert saved.json()["policies"]["sales:read"]["rows"][0]["field"] == "region"

    listed = client.get("/api/v1/data-policies", headers=headers).json()
    assert listed["policies"]["sales:read"]["columns"]["analytics.sales.orders"]["deny"] == [
        "amount"
    ]

    invalid = client.patch(
        "/api/v1/data-policies",
        headers=headers,
        json={"policies": {"sales:read": {"rows": [{"field": "region", "allowed_values": []}]}}},
    )
    assert invalid.status_code == 400


async def test_admin_api_exposes_v2_traces(gateway, tmp_path, monkeypatch):
    client = _isolated_client(gateway, tmp_path, monkeypatch)
    await gateway.service.search_context("订单", "token-sales-read")

    response = client.get(
        "/api/v1/traces/v2", headers={"X-Auth-Token": "token-admin"}
    )
    assert response.status_code == 200
    assert response.json()
    validate(response.json()[-1], "agent_trace_v2.schema.json")


def test_admin_api_persists_metric_display_edit(gateway, tmp_path, monkeypatch):
    client = _isolated_client(gateway, tmp_path, monkeypatch)
    headers = {"X-Auth-Token": "token-admin"}
    urn = "urn:metric:order_count:v1"

    response = client.put(
        "/api/v1/metrics",
        headers=headers,
        json={
            "metric_urn": urn,
            "display_name": "有效订单量",
            "aliases": ["有效订单", "有效单量"],
            "unit": "笔",
            "confidence": 0.9,
        },
    )
    assert response.status_code == 200
    assert response.json()["accepted"] is True
    assert response.json()["metric"]["display_name"] == "有效订单量"

    metrics_path = tmp_path / "semantics" / "metrics.yaml"
    document = yaml.safe_load(metrics_path.read_text(encoding="utf-8"))
    persisted = next(item for item in document["metrics"] if item["metric_urn"] == urn)
    assert persisted["display_name"] == "有效订单量"
    assert persisted["aliases"] == ["有效订单", "有效单量"]
    assert persisted["unit"] == "笔"
    assert persisted["confidence"] == 0.9

    listed = client.get("/api/v1/metrics", headers=headers).json()
    assert next(item for item in listed if item["metric_urn"] == urn)["unit"] == "笔"

    invalid = client.put(
        "/api/v1/metrics", headers=headers, json={"metric_urn": urn, "confidence": 1.5}
    )
    assert invalid.status_code == 400
    assert "取值无效" in invalid.json()["detail"]


def test_admin_api_rejects_metric_caliber_change(gateway, tmp_path, monkeypatch):
    client = _isolated_client(gateway, tmp_path, monkeypatch)
    metrics_path = tmp_path / "semantics" / "metrics.yaml"
    before = metrics_path.read_text(encoding="utf-8")

    response = client.put(
        "/api/v1/metrics",
        headers={"X-Auth-Token": "token-admin"},
        json={"metric_urn": "urn:metric:order_count:v1", "aggregation": "sum"},
    )
    assert response.status_code == 400
    assert "口径字段" in response.json()["detail"]
    assert metrics_path.read_text(encoding="utf-8") == before


def test_admin_api_persists_policy_replacement(gateway, tmp_path, monkeypatch):
    client = _isolated_client(gateway, tmp_path, monkeypatch)
    headers = {"X-Auth-Token": "token-admin"}
    policies_path = tmp_path / "config" / "policies.yaml"
    expected = {
        "sales:read": ["urn:metric:order_count:v1"],
        "admin:write": ["*"],
    }

    response = client.patch(
        "/api/v1/policies", headers=headers, json={"policies": expected}
    )
    assert response.status_code == 200
    assert response.json() == expected
    document = yaml.safe_load(policies_path.read_text(encoding="utf-8"))
    assert document["policies"] == expected
    assert client.get("/api/v1/policies", headers=headers).json() == expected

    raw_response = client.patch(
        "/api/v1/policies", headers=headers, json={"ops:read": ["device:*"]}
    )
    assert raw_response.status_code == 200
    assert raw_response.json() == {"ops:read": ["device:*"]}

    invalid = client.patch(
        "/api/v1/policies", headers=headers, json={"policies": {"": ["*"]}}
    )
    assert invalid.status_code == 400
    document = yaml.safe_load(policies_path.read_text(encoding="utf-8"))
    assert document["policies"] == {"ops:read": ["device:*"]}

def test_sources_are_tenant_isolated(gateway, tmp_path, monkeypatch):
    """数据源按 tenant 隔离：beta 不得看到 acme 的数据源。"""
    client = _isolated_client(gateway, tmp_path, monkeypatch)
    acme = {"X-Auth-Token": "token-admin"}          # acme/admin
    # beta 用拥有 admin scope 的本地 JWT 需要另签，这里用 dev 身份注入一个 beta admin 令牌。
    # acme 新建一个数据源（此时 provider 仍是默认，token-admin 可用）
    created = client.post(
        "/api/v1/sources", headers=acme,
        json={"id": "acme-only", "type": "business_system"},
    )
    assert created.status_code == 201
    acme_ids = {item["id"] for item in client.get("/api/v1/sources", headers=acme).json()}

    # 切到 beta admin 身份，验证隔离
    from core.identity import Identity, StaticIdentityProvider

    beta_provider = StaticIdentityProvider(
        {
            "beta-admin": Identity(
                subject="beta-admin", tenant="beta",
                scopes=frozenset({"admin:read", "admin:write"}),
            )
        }
    )
    monkeypatch.setattr(gateway.service._permissions, "_identity_provider", beta_provider)
    beta = {"X-Auth-Token": "beta-admin"}
    beta_ids = {item["id"] for item in client.get("/api/v1/sources", headers=beta).json()}
    assert "acme-only" in acme_ids
    assert "acme-only" not in beta_ids

    # beta 不能改/删 acme 的数据源
    assert client.patch(
        "/api/v1/sources/acme-only", headers=beta, json={"health": "down"}
    ).status_code == 404
    assert client.delete("/api/v1/sources/acme-only", headers=beta).status_code == 404
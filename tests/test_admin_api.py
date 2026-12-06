"""Admin API 与 MCP 共享权限网关：无令牌拒绝，指标/审计/轨迹可读。"""

from __future__ import annotations

import shutil
from pathlib import Path

import yaml
from fastapi.testclient import TestClient

import core.admin_api.app as admin_app_module
from core.admin_api.app import create_admin_app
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
    return TestClient(create_admin_app(gateway))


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

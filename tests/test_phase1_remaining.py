"""Phase 1 剩余项：目录命名空间 ACL、external 镜像状态、数据策略文件化与标签规则。"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import core.admin_api.app as admin_app_module
from core.admin_api.app import create_admin_app
from core.context_gateway import bootstrap_gateway
from core.errors import ContractViolationError
from core.governance.data_policy import DataPolicyStore


@pytest.fixture
async def admin_client(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("PLATFORM_PASSWORD_JWT_SECRET", "test-secret-with-32-bytes-minimum-length!")
    policy_path = tmp_path / "config" / "data_policies.yaml"
    policy_path.parent.mkdir(parents=True, exist_ok=True)
    policy_path.write_text('version: "1.0.0"\npolicies: {}\n', encoding="utf-8")
    real = admin_app_module.DataPolicyStore
    monkeypatch.setattr(
        admin_app_module,
        "DataPolicyStore",
        lambda *args, **kwargs: real(policy_path),
    )
    gateway = await bootstrap_gateway()
    client = TestClient(create_admin_app(gateway))
    yield client
    await gateway.service._audit.close()


def test_data_policy_default_file_and_missing_fail_closed(tmp_path: Path):
    with pytest.raises(ContractViolationError):
        DataPolicyStore(tmp_path / "missing.yaml").load()

    policies = DataPolicyStore().load()
    assert "pii" in policies["ops:read"].deny_tags
    assert "customer_email" in policies["sales:read"].columns["analytics.sales.orders"].mask


def test_namespace_acl_api_persists_and_asset_inherits(admin_client):
    headers = {"X-Auth-Token": "token-admin"}
    saved = admin_client.put(
        "/api/v1/asset-namespaces/scopes/analytics.sales",
        headers=headers,
        json={"scopes": ["finance:read", "sales:read"]},
    )
    assert saved.status_code == 200
    assert saved.json() == {
        "namespace": "analytics.sales",
        "scopes": ["finance:read", "sales:read"],
    }

    listed = admin_client.get("/api/v1/asset-namespaces/scopes", headers=headers)
    assert listed.status_code == 200
    assert any(
        item["namespace"] == "analytics.sales"
        and item["scopes"] == ["finance:read", "sales:read"]
        for item in listed.json()
    )

    created = admin_client.post(
        "/api/v1/assets",
        headers=headers,
        json={
            "namespace": "analytics.sales.invoice",
            "kind": "table",
            "owner": "data-team",
            "scopes": [],
        },
    )
    assert created.status_code == 201
    catalog = admin_client.app.state.asset_catalog
    assert catalog.effective_scopes("analytics.sales.invoice", tenant="acme") == {
        "finance:read",
        "sales:read",
    }

    invalid = admin_client.put(
        "/api/v1/asset-namespaces/scopes/bad.namespace.level.too.deep",
        headers=headers,
        json={"scopes": ["sales:read"]},
    )
    assert invalid.status_code == 400


def test_external_asset_mirror_sync_requires_registered_source(admin_client):
    headers = {"X-Auth-Token": "token-admin"}
    source = admin_client.post(
        "/api/v1/sources",
        headers=headers,
        json={"id": "kafka:orders", "type": "business_system", "health": "ok"},
    )
    assert source.status_code == 201

    created = admin_client.post(
        "/api/v1/assets",
        headers=headers,
        json={
            "namespace": "ext.crm.orders",
            "kind": "external",
            "owner": "data-team",
            "source_ref": "kafka:orders",
        },
    )
    assert created.status_code == 201
    assert created.json()["mirror_status"] == "pending"

    synced = admin_client.post(
        "/api/v1/assets/ext.crm.orders/sync", headers=headers, json={}
    )
    assert synced.status_code == 200
    assert synced.json()["mirror_status"] == "mirrored"
    assert synced.json()["mirrored_at"] is not None

    detail = admin_client.get("/api/v1/assets/ext.crm.orders", headers=headers)
    assert detail.json()["mirror_status"] == "mirrored"

    orphan = admin_client.post(
        "/api/v1/assets",
        headers=headers,
        json={
            "namespace": "ext.crm.legacy",
            "kind": "external",
            "owner": "data-team",
            "source_ref": "missing:source",
        },
    )
    assert orphan.status_code == 201
    failed = admin_client.post(
        "/api/v1/assets/ext.crm.legacy/sync", headers=headers, json={}
    )
    assert failed.status_code == 409
    legacy = admin_client.get("/api/v1/assets/ext.crm.legacy", headers=headers)
    assert legacy.json()["mirror_status"] == "failed"

    table = admin_client.post(
        "/api/v1/assets",
        headers=headers,
        json={
            "namespace": "analytics.sales.manual",
            "kind": "table",
            "owner": "data-team",
        },
    )
    assert table.status_code == 201
    not_external = admin_client.post(
        "/api/v1/assets/analytics.sales.manual/sync", headers=headers, json={}
    )
    assert not_external.status_code == 400


def test_data_policy_patch_roundtrips_tag_rules(admin_client):
    headers = {"X-Auth-Token": "token-admin"}
    payload = {
        "policies": {
            "sales:read": {
                "rows": [{"field": "region", "allowed_values": ["华东区"]}],
                "columns": {"analytics.sales.orders": {"deny": ["amount"], "mask": ["customer_email"]}},
                "deny_tags": ["pii"],
                "require_tags": ["approved"],
            }
        }
    }
    saved = admin_client.patch("/api/v1/data-policies", headers=headers, json=payload)
    assert saved.status_code == 200
    policy = saved.json()["policies"]["sales:read"]
    assert policy["deny_tags"] == ["pii"]
    assert policy["require_tags"] == ["approved"]
